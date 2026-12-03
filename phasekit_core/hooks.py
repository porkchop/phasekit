"""phasekit's Claude Code hooks as one module (C1 stage 3, design §5).

Replaces, at 395cd98:
  * .claude/hooks/deny-dangerous-commands.sh (1-1095) — the PreToolUse (Bash)
    command guard: `guard_main`; its rules are ported function by function
    (`unwrap`, `git_writes`, `destructive_push`, `destructive_git`,
    `check_git`, `protected`, `empty_unset`, `rm_destroys_repo`,
    `check_words`, `echoed_text`, `piped_script`: GUARD_PY 384-1019,
    verbatim where the parse does not enter). What changes is the PARSE: the
    hand tokenizer (`tokens`/`segments`/`substitutions`/`split_heredocs`,
    192-383 and 1023-1062) is replaced by mvdan/sh's AST (`shfmt --to-json`,
    v3.15.0), walked to EVERY command: lists, pipelines, subshells, blocks,
    functions, if/for/while/case bodies, $(…) and backticks, <(…)/>(…),
    heredocs and herestrings fed to a shell, `bash -c`/`sh -c`/`eval`
    strings (parsed again), the wrappers `unwrap` strips.
  * .claude/hooks/wrapup-nudge.sh (1-199) — `nudge_main`, byte for byte in
    its messages, markers and cadence.
  * plugin/hooks/run-hook.sh's duties (1-121): the plugin's business check,
    the vendored project's step-aside, and the guard probe (`probe_main`).
  * .claude/hooks/require-verdict.sh (1-128) — RETIRED (design §1.1): the
    verdict is the turn's structured output; the name still dispatches, to a
    no-op, so an old hooks.json that wires it costs nothing.

"Under the loop" is unchanged: PHASEKIT_ARTIFACTS_DIR and PHASEKIT_ITER_MARKER
both non-empty (the loop exports both before its first turn; their paths need
not exist). Under the loop the guard is FAIL-CLOSED: no shfmt, a command
shfmt cannot parse, a nesting deeper than the walk follows, a command word or
a protected git argument that is not a plain literal (row 1300) — each is
refused with a line naming the cause. In an interactive session (a human's)
the narrow regex over the command text stands in when the parse cannot run,
so a human is never wedged. Stdlib only; the module imports nothing else from
the package (a hook runs on every tool call).
"""

import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys

REFUSE = 2          # the PreToolUse / UserPromptSubmit "block" exit status
ALLOW = 0
HOOK_NAMES = ("deny-dangerous-commands", "wrapup-nudge")
RETIRED_HOOKS = ("require-verdict",)


def _drain():
    try:
        return sys.stdin.read()
    except Exception:
        return ""


def under_the_loop(env=None):
    """The guard's predicate (deny-dangerous-commands.sh 82-85)."""
    e = os.environ if env is None else env
    return bool(e.get("PHASEKIT_ARTIFACTS_DIR")) and bool(e.get("PHASEKIT_ITER_MARKER"))


# ---------------------------------------------------------------------------
# The command guard: messages (deny-dangerous-commands.sh _deny, 92-100)
# ---------------------------------------------------------------------------

def deny_line(kind, what):
    if kind == "loop":
        return ("phasekit: the loop owns every commit — `%s` writes this repository's history, refs or index, "
                "so it is refused; write your verdict instead (artifacts/phase-update.json, phase-approval.json "
                "or project-complete.json) and the loop commits it, verify-gated." % what)
    if kind == "remote":
        # NEW (C1 stage 4, session 9, O11): fetch/pull get their own reason
        return ("phasekit: the loop owns every commit — `%s`: the container is offline and the loop owns the refs; "
                "a fetch/pull/clean writes refs or the worktree, so it is refused; write your verdict instead "
                "(artifacts/phase-update.json, phase-approval.json or project-complete.json) and the loop commits "
                "it, verify-gated." % what)
    if kind == "unjudged":
        # NEW (C1 stage 3, design §5): the fail-closed refusal under the loop.
        return ("phasekit: the loop owns every commit — the command guard cannot judge this command (%s), so "
                "under the loop it is refused; run it with plain literal command words and git arguments, or "
                "write your verdict instead (artifacts/phase-update.json, phase-approval.json or "
                "project-complete.json) and the loop commits it, verify-gated." % what)
    # C1 stage 4, session 9 (F17): the bash's "destructive" overstated — the rule is about THIS
    # repository; a path that is not one of its ancestors (`rm -rf ~`, /etc) is the container's business.
    return ("Blocked dangerous command pattern: %s — destroys this repository's history or tree, so refused in "
            "every session (an ordinary write such as a plain git push is not)." % what)


# The regex that stands in for the parse in an INTERACTIVE session only
# (deny-dangerous-commands.sh 88, PK_GUARD_DESTRUCTIVE_RE; GNU ERE there,
# Python re here — the same pattern text). Under the loop nothing stands in:
# a command the parse cannot judge is refused. The loop-rule regex
# (line 89) is retired with the loop's regex path.
DESTRUCTIVE_RE_TEXT = (r"(^|[^A-Za-z0-9_./-])(git\s+((-c|-C)\s+\S+\s+)*(reset\s+--har?d?|clean\s+-\w*(f\w*d|d\w*f)|"
                       r"push(\s[^;&|#]*)?\s(--for|--mir|--del|--pru|-\w*[fd]\b|\+|:\S)|tag\s+(-\w*[df]|--del|--for))|"
                       r"sudo\s|shred\s|rm\s+(\S+\s+)*-\w*[rR]\w*\s+(\S+\s+)*(\S*/)?\.git(\s|$|/(objects|refs)))")
DESTRUCTIVE_RE = re.compile(DESTRUCTIVE_RE_TEXT)


def regex_verdict(cmd):
    """The interactive fallback (GUARD_PY 1077-1084)."""
    # C1-DEVIATION 10: minus the heredoc split — a parse that failed cannot say
    # which heredoc a shell reads, so the regex reads the whole text.
    m = DESTRUCTIVE_RE.search(cmd)
    if m:
        return ("destructive", re.sub(r"\s+", " ", m.group(2)).strip())
    return None


# ---------------------------------------------------------------------------
# The parser: shfmt --to-json (mvdan/sh v3.15.0)
# ---------------------------------------------------------------------------

SHFMT_PIN = "v3.15.0"


def shfmt_path(env=None):
    """PHASEKIT_SHFMT (a path; a dev/test override, never forwarded) wins,
    else `shfmt` on PATH; None when neither is an executable file. A set but
    unusable PHASEKIT_SHFMT is None — never a silent fallback to PATH."""
    e = os.environ if env is None else env
    p = e.get("PHASEKIT_SHFMT", "")
    if p:
        return p if os.path.isfile(p) and os.access(p, os.X_OK) else None
    return shutil.which("shfmt", path=e.get("PATH", os.defpath))


class Unjudged(Exception):
    """The parse cannot judge the command (the fail-closed cause)."""


class Deny(Exception):
    def __init__(self, kind, what):
        Exception.__init__(self, what)
        self.kind, self.what = kind, what


def parse(text):
    """The bash AST of `text` (a dict) and its bytes, or Unjudged."""
    exe = _G["shfmt"]
    if not exe:
        raise Unjudged("shfmt is not installed: PHASEKIT_SHFMT is unset or unusable and no shfmt is on PATH")
    data = text.encode("utf-8", "surrogateescape")
    try:
        r = subprocess.run([exe, "-ln=bash", "--to-json"], input=data, capture_output=True, timeout=10, cwd="/")
    except Exception as e:      # noqa: BLE001 — any failure to run the parser is a cause
        raise Unjudged("shfmt could not run: %s" % e)
    if r.returncode != 0:
        why = r.stderr.decode("utf-8", "replace").strip().splitlines()
        raise Unjudged("shfmt cannot parse it: %s" % (why[0] if why else "exit %d" % r.returncode))
    try:
        return json.loads(r.stdout), data
    except ValueError:
        raise Unjudged("shfmt printed no syntax tree")


class W(str):
    """A word as the shell passes it (quotes removed), and whether it is a
    plain literal: Lit / '…' / $'…' / "…" holding only literal text.
    NEW (C1 stage 4, review G1): `brace` — the word holds an unquoted brace
    expansion ({a,b} / {a..b}); such a word is never a plain literal."""
    lit = True
    brace = False

    def __new__(cls, text, lit=True, brace=False):
        s = str.__new__(cls, text)
        s.lit = lit
        s.brace = brace
        return s


def _src(node, data):
    return data[node["Pos"]["Offset"]:node["End"]["Offset"]].decode("utf-8", "surrogateescape")


def _unescape(text, dq=False):
    """Quote removal for a literal part: an unquoted backslash escapes the next
    character (a backslash-newline is removed); inside "…" only $ ` " \\ and a
    newline are escapable."""
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            nx = text[i + 1]
            if nx == "\n":
                i += 2
                continue
            if not dq or nx in "$`\"\\":
                out.append(nx)
                i += 2
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _ansi_c(text):
    """$'…' (GUARD_PY ansi_c, 258-269): unicode_escape over the body."""
    try:
        return text.encode("utf-8").decode("unicode_escape")
    except (UnicodeDecodeError, UnicodeEncodeError):
        return text


# NEW (C1 stage 4, review G1): brace expansion. mvdan/sh leaves `{git,push}`
# one Lit (bash expands it at run time, before every other expansion), so the
# word the old lexer and the first parse saw was not the argv that runs. A
# word holding an unquoted brace sequence is NOT a plain literal; when every
# part of it is literal text the guard also expands it as bash does and judges
# the argv that runs (so a destructive one is named in every session).
BRACE_SEQ = re.compile(r"^(-?\d+)\.\.(-?\d+)(?:\.\.(-?\d+))?$|^([A-Za-z])\.\.([A-Za-z])(?:\.\.(-?\d+))?$")
BRACE_LIMIT = 256       # alternatives one word may expand to before the guard stops expanding


class TooMany(Exception):
    pass


def _find_brace(chunks):
    """(open, close, kind) of the first brace expression bash would expand in
    `chunks` — a list of (text, active): an active chunk is one unquoted,
    unescaped character — or None."""
    n = len(chunks)
    for i in range(n):
        if chunks[i] != ("{", True) or (i and chunks[i - 1] == ("$", True)):
            continue
        depth, j, comma = 0, i + 1, False
        while j < n:
            c = chunks[j]
            if c == ("{", True):
                depth += 1
            elif c == ("}", True):
                if depth == 0:
                    break
                depth -= 1
            elif c == (",", True) and depth == 0:
                comma = True
            j += 1
        if j >= n:
            continue
        if comma:
            return i, j, "comma"
        body = chunks[i + 1:j]
        if body and all(a for _, a in body) and BRACE_SEQ.match("".join(t for t, _ in body)):
            return i, j, "seq"
    return None


def _brace_seq(text):
    m = BRACE_SEQ.match(text)
    if m.group(1) is not None:
        a, b, step = int(m.group(1)), int(m.group(2)), abs(int(m.group(3) or 1)) or 1
        width = max(len(m.group(1)), len(m.group(2))) if re.match(r"^-?0\d", m.group(1)) or \
            re.match(r"^-?0\d", m.group(2)) else 0
        vals = range(a, b + 1, step) if a <= b else range(a, b - 1, -step)
        if len(vals) > BRACE_LIMIT:
            raise TooMany()
        return [("%0*d" % (width, v)) if width else str(v) for v in vals]
    a, b, step = ord(m.group(4)), ord(m.group(5)), abs(int(m.group(6) or 1)) or 1
    vals = range(a, b + 1, step) if a <= b else range(a, b - 1, -step)
    return [chr(v) for v in vals]


def _brace_expand(chunks):
    """bash's brace expansion over `chunks` (the alternatives, left to right,
    each a chunk list); TooMany past BRACE_LIMIT."""
    found = _find_brace(chunks)
    if not found:
        return [chunks]
    i, j, kind = found
    pre, body, post = chunks[:i], chunks[i + 1:j], chunks[j + 1:]
    if kind == "seq":
        alts = [[(c, False) for c in v] for v in _brace_seq("".join(t for t, _ in body))]
    else:
        alts, cur, depth = [], [], 0
        for c in body:
            if c == ("{", True):
                depth += 1
            elif c == ("}", True):
                depth -= 1
            if c == (",", True) and depth == 0:
                alts.append(cur); cur = []
            else:
                cur.append(c)
        alts.append(cur)
    out = []
    tails = _brace_expand(post)
    for a in alts:
        for x in _brace_expand(a):
            for y in tails:
                out.append(pre + x + y)
                if len(out) > BRACE_LIMIT:
                    raise TooMany()
    return out


def word(node, data, braces=True):
    """A Word node as the shell passes it, with W.lit. An expansion keeps its
    source text ($X, ${…}, $(…), `…`), as the old lexer did. With `braces`
    (C1 stage 4, G1) an unquoted brace sequence makes the word non-literal
    and, when every part is literal text, W.alts holds bash's expansion of
    it (the words that run; an unquoted empty one dropped, as bash drops it)."""
    if node is None:
        return W("", True)
    parts, lit, chunks = [], True, []
    short = [None]      # session 8: the index of a `$NAME` part a name character may follow ("$D"t)

    def lit_after(text):
        if short[0] is not None and text[:1] and (text[0].isalnum() or text[0] == "_"):
            i = short[0]
            parts[i] = "${" + parts[i][1:] + "}"
        short[0] = None

    def exp(q):
        v = _src(q, data)
        parts.append(v)
        short[0] = len(parts) - 1 if q.get("Type") == "ParamExp" and q.get("Short") else None
        return v
    for p in node.get("Parts") or []:
        t = p.get("Type")
        if t == "Lit":
            raw = p.get("Value", "")
            lit_after(_unescape(raw))
            parts.append(_unescape(raw))
            k = 0
            while k < len(raw):
                if raw[k] == "\\" and k + 1 < len(raw):
                    if raw[k + 1] != "\n":
                        chunks.append((raw[k + 1], False))
                    k += 2
                    continue
                chunks.append((raw[k], True))
                k += 1
        elif t == "SglQuoted":
            v = p.get("Value", "")
            v = _ansi_c(v) if p.get("Dollar") else v
            lit_after(v)
            parts.append(v)
            chunks.extend((c, False) for c in v)
        elif t == "DblQuoted":
            for q in p.get("Parts") or []:
                if q.get("Type") == "Lit":
                    v = _unescape(q.get("Value", ""), dq=True)
                    lit_after(v)
                    chunks.extend((c, False) for c in v)
                    parts.append(v)
                else:
                    v = exp(q)
                    chunks.append((v, None))
                    lit = False
        else:
            v = exp(p)
            chunks.append((v, None))
            lit = False
    w = W("".join(parts), lit)
    if braces and _find_brace(chunks):
        w = W(w, False, True)
        w.alts = None
        if True:    # session 9 (O1): an expansion inside stays its source text in each alternative
            try:
                w.alts = ["".join(t for t, _ in x) for x in _brace_expand(chunks)]
            except (TooMany, RecursionError):
                w.alts = None
    return w


def expand_braces(words):
    """The argv bash runs for `words` (G1): a brace word with an expansion is
    replaced by its alternatives, each non-literal and marked `brace`."""
    out = []
    for w in words:
        alts = getattr(w, "alts", None) if getattr(w, "brace", False) else None
        if alts is None:
            out.append(w)
        else:
            out.extend(W(a, False, True) for a in alts if a != "")
    return out


def assign_word(a, data):
    """`NAME=value` of an Assign node (a prefix assignment)."""
    name = (a.get("Name") or {}).get("Value", "")
    if a.get("Naked"):
        return W(name, True)
    if a.get("Value") is not None:
        v = word(a["Value"], data, braces=False)      # an assignment's value is not brace-expanded
        return W(name + ("+=" if a.get("Append") else "=") + v, v.lit)
    return W(_src(a, data), False)


# ---------------------------------------------------------------------------
# The rules (GUARD_PY, verbatim unless marked)
# ---------------------------------------------------------------------------

SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "ash", "mksh", "fish"}
REMOTE = {"ssh", "docker", "kubectl", "podman"}
KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}", "esac", "time", "coproc"}

_G = {"loop": False, "shfmt": None, "start": "/", "cmd": "", "project": [], "protected": [], "configs": [],
      "env": os.environ}


def git_out(args, cwd):
    try:
        r = subprocess.run(["git"] + args, cwd=cwd, capture_output=True, text=True, timeout=5,
                           env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


def common_dir(d):
    """GUARD_PY common_dir (158-171)."""
    if not d:
        return None
    probe = d
    while not os.path.isdir(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            return None
        probe = parent
    out = git_out(["rev-parse", "--git-common-dir"], probe)
    return os.path.realpath(os.path.join(probe, out)) if out else None


def project():
    """GUARD_PY project (173-182)."""
    if not _G["project"]:
        found = None
        art = _G["env"].get("PHASEKIT_ARTIFACTS_DIR")
        for d in ([os.path.dirname(art.rstrip("/"))] if art else []) + [_G["env"].get("CLAUDE_PROJECT_DIR"), _G["start"]]:
            found = common_dir(d) if d else None
            if found:
                break
        _G["project"].append(found)
    return _G["project"][0]


def expand(w, cwd):
    """GUARD_PY expand (184-190)."""
    w = os.path.expanduser(os.path.expandvars(w))
    if "$" in w or "`" in w:
        return None
    if cwd is None and not os.path.isabs(w):
        return None
    return os.path.normpath(os.path.join(cwd or "/", w))


def skip_opts(words, j, with_arg=()):
    while j < len(words) and words[j].startswith("-") and words[j] != "-":
        j += 2 if words[j] in with_arg else 1
    return j


def unwrap(words, env):
    """GUARD_PY unwrap (389-473): strip assignments, keywords and wrappers —
    the words of the real command. C1: an `env -S` string that is not a plain
    literal cannot be judged (under the loop)."""
    while words:
        w0 = words[0]
        b = os.path.basename(w0)
        if ASSIGN.match(w0):
            k, v = w0.split("=", 1); env[k] = v; words = words[1:]; continue
        if w0 == "function" and len(words) > 1:
            words = words[2:]; continue
        if w0 == "time" and words[1:2] in (["-p"], ["--"]):
            words = words[2:]; continue
        if w0 == "time" and len(words) > 1 and words[1].startswith("-"):
            words = words[skip_opts(words, 1, ("-f", "-o", "--format", "--output")):]; continue
        if w0 == "--" and len(words) > 1:
            words = words[1:]; continue
        if w0 in KEYWORDS:
            words = words[1:]; continue
        if b == "sudo":
            raise Deny("destructive", "sudo")
        if b == "env":
            j = 1
            while j < len(words):
                a = words[j]
                split_arg = None
                if a in ("-S", "--split-string") and j + 1 < len(words):
                    split_arg, drop = words[j + 1], 2
                elif a.startswith("--split-string="):
                    split_arg, drop = W(a.split("=", 1)[1], getattr(a, "lit", True)), 1
                elif a.startswith("-S") and len(a) > 2:
                    split_arg, drop = W(a[2:], getattr(a, "lit", True)), 1
                if split_arg is not None:
                    if _G["loop"] and not getattr(split_arg, "lit", True):
                        raise Unjudged("an env -S string is not a literal")
                    try:
                        split = shlex.split(split_arg)
                    except ValueError:
                        split = split_arg.split()
                    words = words[:j] + [W(x, "$" not in x) for x in split] + words[j + drop:]
                    continue
                if a in ("-C", "--chdir") and j + 1 < len(words):
                    env["__CWD__"] = words[j + 1]; j += 2; continue
                if a.startswith("--chdir=") or (a.startswith("-C") and len(a) > 2):
                    env["__CWD__"] = a.split("=", 1)[1] if a.startswith("--chdir=") else a[2:]; j += 1; continue
                if a in ("-u", "--unset"):
                    j += 2
                elif ASSIGN.match(a):
                    k, v = a.split("=", 1); env[k] = v; j += 1
                elif a.startswith("-"):
                    j += 1
                else:
                    break
            words = words[j:]; continue
        if b in ("command", "builtin", "nohup", "setsid", "chronic", "unbuffer", "busybox", "toybox"):
            words = words[skip_opts(words, 1):]; continue
        # NEW (C1 stage 4, review G3): wrappers the bash guard did not strip.
        if b == "exec":     # `exec -a NAME cmd`: NAME is argv[0], the NEXT word runs
            j = 1           # session 6: `-a` inside a cluster (`-ca`, `-cla`) takes the next word too
            while j < len(words) and words[j].startswith("-") and words[j] not in ("-", "--"):
                j += 2 if "a" in words[j][1:] else 1
            if j < len(words) and words[j] == "--":
                j += 1
            words = words[j:]; continue
        if b == "unshare":
            j = 1
            while j < len(words) and words[j].startswith("-") and words[j] != "-":
                a = words[j]
                if a in ("-w", "--wd") and j + 1 < len(words):
                    env["__CWD__"] = words[j + 1]
                elif a.startswith("--wd="):
                    env["__CWD__"] = a.split("=", 1)[1]
                elif a in ("-R", "--root") or a.startswith("--root="):
                    env["__NOCWD__"] = "1"
                j += 2 if a in UNSHARE_OPT_ARG else 1
            words = words[j:]; continue
        if b in ("doas", "run0"):
            words = words[skip_opts(words, 1, RUN0_OPT_ARG):]; continue
        if b == "systemd-run":      # runs in / unless told otherwise: the cwd is not this one
            env["__NOCWD__"] = "1"
            words = words[skip_opts(words, 1, SYSTEMD_RUN_OPT_ARG):]; continue
        if b == "chroot":           # chdir("/") inside the new root: the cwd is unknown
            env["__NOCWD__"] = "1"
            words = words[skip_opts(words, 1, ("--userspec", "--groups")) + 1:]; continue
        if b == "watch":            # `watch CMD…` runs `sh -c "CMD …"`; with -x/--exec, the argv
            j = skip_opts(words, 1, ("-n", "--interval", "-q", "--equexit"))
            if any(a in ("-x", "--exec") or (a[:1] == "-" and a[1:2] != "-" and "x" in a[1:])
                   for a in words[1:j]):
                words = words[j:]; continue
            return _as_body(words[j:]) if j < len(words) else []
        if b == "parallel":         # the command words up to `:::` run through a shell, once per input
            j = skip_opts(words, 1, PARALLEL_OPT_ARG)
            k = j
            while k < len(words) and words[k] not in PARALLEL_SEPS:
                k += 1
            inputs = [w for w in words[k:] if w not in PARALLEL_SEPS]
            if k > j:       # session 10: each input is appended (or fills {}); with none, stdin's lines do
                cmd = [str(w) for w in words[j:k]]
                srcs = [str(x) for x in inputs] if inputs else [STDIN_MARK]
                lines = []
                for it in srcs[:16]:
                    q = shlex.quote(it) if it != STDIN_MARK else it
                    lines.append(" ".join(x.replace("{}", q) for x in cmd) if any("{}" in x for x in cmd)
                                 else " ".join(cmd + [q]))
                return _as_body([W(x) for x in lines], "\n")
            return _as_body(inputs, "\n") if inputs else []
        if b == "ssh":              # the words after the host are the remote shell's command line
            j = skip_opts(words, 1, SSH_OPT_ARG)
            if j + 1 >= len(words):
                return []           # a bare `ssh host`: nothing runs here to judge
            env["__NOCWD__"] = "1"
            return _as_body(words[j + 1:])
        if b in ("nice", "ionice", "stdbuf", "time"):
            words = words[skip_opts(words, 1, ("-n", "-c", "-p", "-i", "-o", "-e", "-f")):]; continue
        if b == "timeout":
            words = words[skip_opts(words, 1, ("-s", "-k", "--signal", "--kill-after")) + 1:]; continue
        if b == "flock":
            words = words[skip_opts(words, 1, ("-w", "-E", "--timeout", "--conflict-exit-code")) + 1:]
            if words[:1] in (["-c"], ["--command"]):        # session 8: `flock L -c 'cmd'`
                return _as_body(words[1:2]) if len(words) > 1 else []
            continue
        # --- session 8: the enumerable wrappers (so a refusal names the real command) ---
        if b in ("linux32", "linux64", "ts", "tsp", "proot", "firejail", "caffeinate", "xvfb-run",
                 "dbus-run-session", "ssh-agent", "valgrind", "faketime", "numactl", "setpriv", "prlimit",
                 "chpst", "nsenter", "strace", "ltrace", "taskset", "chrt", "setarch"):
            j = skip_opts(words, 1, WRAPPER_OPT_ARG.get(b, ()))
            if b == "faketime" or b == "chrt" or b == "setarch" or \
                    (b == "taskset" and not set(words[1:j]) & {"-p", "-c", "--cpu-list", "--pid"}):
                j += 1      # the timestamp, the priority, the arch, the mask
            if j < len(words) and words[j] == "--":
                j += 1
            words = words[j:]; continue
        if b == "gdb":
            if "--args" in words:
                words = words[words.index("--args") + 1:]; continue
            return []
        if b in ("su", "runuser", "sg", "script"):
            body = None
            for k, a in enumerate(words[1:], 1):
                if a in ("-c", "--command") and k + 1 < len(words):
                    body = words[k + 1]; break
                if a.startswith("--command="):
                    body = W(a.split("=", 1)[1], getattr(a, "lit", True)); break
                if a.startswith("-") and not a.startswith("--") and "c" in a[1:] and b in ("script", "su") \
                        and k + 1 < len(words):
                    body = words[k + 1]; break
            if body is not None:
                return _as_body([body])
            if b == "runuser" and "--" in words:
                words = words[words.index("--") + 1:]; continue
            if b == "sg" and len(words) >= 3 and not words[1].startswith("-"):
                return _as_body(words[2:3])
            return []
        if b == "expect":
            for k, a in enumerate(words[1:], 1):
                if a == "-c" and k + 1 < len(words):
                    m = re.search(r"\bspawn\s+([^;\n]*)", str(words[k + 1]))
                    return _as_body([W(m.group(1), getattr(words[k + 1], "lit", True))]) if m else []
            return []
        if b == "xargs":
            env["__XARGS__"] = "1"
            # session 10 (F2): the options as xargs parses them — clusters (`-0I{}`, `-rtI{}`),
            # spaced arguments (`-n 1`, `-d '\n'`), `-i[R]`, `--replace[=R]`, BSD `-J R`
            j = 1
            while j < len(words):
                a = str(words[j])
                if a == "--":
                    j += 1
                    break
                if a.startswith("--"):
                    n, eq, v = a.partition("=")
                    if n in ("--replace", "-replace"):
                        env["__XARGS_REPL__"] = v if eq else "{}"
                    elif not eq and n in XARGS_LONG_ARG:
                        j += 1
                    j += 1
                    continue
                if not a.startswith("-") or a == "-":
                    break
                k = 1
                while k < len(a):
                    ch = a[k]
                    if ch in "IJ":
                        val = a[k + 1:] or (str(words[j + 1]) if j + 1 < len(words) else "")
                        if not a[k + 1:]:
                            j += 1
                        env["__XARGS_REPL__"] = val
                        break
                    if ch == "i":
                        env["__XARGS_REPL__"] = a[k + 1:] or "{}"
                        break
                    if ch in "el":
                        break       # -e[EOF] / -l[N]: optional, glued
                    if ch in XARGS_SHORT_ARG:
                        if not a[k + 1:]:
                            j += 1
                        break
                    k += 1
                j += 1
            words = words[j:]
            # session 8: what xargs fills from stdin is STDIN_MARK — the placeholder's place,
            # else one appended argument (no command at all: xargs runs echo)
            repl = env.get("__XARGS_REPL__")
            if words and repl:
                words = [W(str(w).replace(repl, STDIN_MARK), getattr(w, "lit", True) and repl not in w)
                         if repl in w else w for w in words]
            elif words and not (os.path.basename(str(words[0])) in SHELLS and str(words[-1]).startswith("-")
                                and "c" in str(words[-1])[1:]):
                words = list(words) + [W(STDIN_MARK, False)]
            continue
        break
    return words


ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
XARGS_SHORT_ARG = "adELnPsS"      # -l[N] / -e[EOF] / -i[R] take an optional GLUED value only      # session 10: short options that take an argument (glued or next)
XARGS_LONG_ARG = ("--arg-file", "--delimiter", "--eof", "--max-lines", "--max-args", "--max-procs",
                  "--max-chars", "--process-slot-var")
WRAPPER_OPT_ARG = {     # session 8: options that take an argument, per wrapper
    "strace": ("-o", "-e", "-p", "-s", "-u", "-E", "-a", "-O", "-S", "-P", "-I", "-b", "-X"),
    "ltrace": ("-o", "-e", "-p", "-s", "-u", "-a", "-n", "-l"),
    "nsenter": ("-t", "--target", "-S", "--setuid", "-G", "--setgid", "-r", "-w"),
    "taskset": ("-c",),
    "xvfb-run": ("-n", "-s", "-f", "-e", "-p", "-w", "--server-num", "--server-args", "--auth-file",
                 "--error-file", "--xauth-protocol", "--wait"),
    "dbus-run-session": ("--config-file", "--dbus-daemon"),
    "ssh-agent": ("-a", "-E", "-t", "-P", "-O"),
    "caffeinate": ("-t", "-w"),
    "chpst": ("-u", "-U", "-e", "-/", "-n", "-l", "-L", "-m", "-d", "-o", "-p", "-f", "-c", "-r", "-t"),
    "numactl": ("-C", "-N", "-m", "-p", "-i", "--physcpubind", "--cpunodebind", "--membind", "--preferred",
                "--interleave"),
    "setpriv": ("--reuid", "--regid", "--groups", "--ruid", "--euid", "--rgid", "--egid", "--inh-caps",
                "--ambient-caps", "--bounding-set", "--securebits", "--pdeathsig", "--selinux-label",
                "--apparmor-profile", "--landlock-access", "--landlock-rule"),
    "firejail": ("--profile", "--name", "--private"),
    "faketime": ("-f",),
}
GIT_CONFIG_ENV = ("GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT")
GIT_CONFIG_ENV_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")

# NEW (C1 stage 4, review G3): the wrappers' options that take an argument.
UNSHARE_OPT_ARG = ("-S", "--setuid", "-G", "--setgid", "-R", "--root", "-w", "--wd", "--map-user",
                   "--map-group", "--map-users", "--map-groups", "--propagation", "--setgroups")
RUN0_OPT_ARG = ("-u", "-C", "--user", "-g", "--group", "-D", "--chdir", "--setenv", "--unit", "--property",
                "--description", "--slice", "--nice", "--machine", "--background")
SYSTEMD_RUN_OPT_ARG = ("-u", "--unit", "-p", "--property", "--description", "--slice", "-E", "--setenv",
                       "--uid", "--gid", "--nice", "-M", "--machine", "-H", "--host", "--working-directory",
                       "--on-active", "--on-boot", "--on-startup", "--on-unit-active", "--on-unit-inactive",
                       "--on-calendar", "--on-timezone-change", "--on-clock-change", "--timer-property",
                       "--path-property", "--socket-property", "--service-type", "--expand-environment")
PARALLEL_OPT_ARG = ("-j", "--jobs", "-P", "--max-procs", "-S", "--sshlogin", "-I", "-n", "-N", "-L", "--colsep",
                    "-C", "-d", "--delimiter", "-a", "--arg-file", "--joblog", "--results", "--tmpdir",
                    "--workdir", "--wd", "-E", "--timeout", "--delay", "--retries", "--load", "--halt")
PARALLEL_SEPS = (":::", "::::", ":::+", "::::+")
SSH_OPT_ARG = ("-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L", "-l", "-m", "-O", "-o", "-p", "-Q",
               "-R", "-S", "-W", "-w", "-B")


def _as_body(words, sep=" "):
    """A wrapper that hands its words to a shell (`watch`, `parallel`, `ssh
    host …`) runs them as `sh -c "<the words joined>"` — so the guard parses
    them as a body, like `bash -c` (C1 stage 4, G3)."""
    return [W("sh"), W("-c"), W(sep.join(words), all(getattr(w, "lit", True) for w in words))]

GIT_OPT_WITH_ARG = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix",
                    "--config-env", "--list-cmds"}
ALWAYS_WRITES = {"commit", "commit-tree", "add", "stage", "rm", "mv", "reset", "restore", "switch", "merge", "rebase",
                 "cherry-pick", "revert", "am", "pull", "fetch", "update-ref", "update-index", "read-tree",
                 "checkout-index", "filter-branch", "filter-repo", "fast-import", "prune", "mergetool",
                 # session 8: the object store and the packed refs are history too
                 "pack-refs", "write-tree", "mktree", "mktag", "unpack-objects", "index-pack"}

KNOWN_SUBS = {"status", "diff", "log", "show", "grep", "blame", "ls-files", "ls-tree", "rev-parse", "rev-list",
              "cat-file", "describe", "shortlog", "reflog", "merge-base", "name-rev", "for-each-ref", "show-ref",
              "whatchanged", "range-diff", "diff-tree", "diff-index", "diff-files", "check-ignore", "check-attr",
              "var", "version", "help", "count-objects", "fsck", "cherry", "format-patch", "archive", "bundle",
              "config", "remote", "branch", "tag", "stash", "worktree", "notes", "submodule", "bisect", "apply",
              "clean", "init", "clone", "push", "gc", "maintenance", "hash-object", "write-tree", "mktree",
              "verify-commit", "verify-tag", "ls-remote", "symbolic-ref", "sparse-checkout", "replace",
              "checkout", "annotate", "show-branch", "request-pull", "mailinfo", "interpret-trailers", "repack",
              "pack-refs", "get-tar-commit-id", "column", "credential", "difftool", "rerere", "range-diff"}

# NEW (C1 stage 3, row 1300): git subcommands no argument can turn into a
# write of history, refs or index — the only ones whose non-literal arguments
# the loop rule does not need to see.
READ_ONLY_SUBS = {"status", "diff", "log", "show", "grep", "blame", "ls-files", "ls-tree", "rev-parse", "rev-list",
                  "cat-file", "describe", "shortlog", "merge-base", "name-rev", "for-each-ref", "show-ref",
                  "whatchanged", "range-diff", "diff-tree", "diff-index", "diff-files", "check-ignore", "check-attr",
                  "var", "version", "help", "count-objects", "cherry", "verify-commit", "verify-tag", "ls-remote",
                  "annotate", "show-branch", "get-tar-commit-id", "column", "interpret-trailers", "mailinfo"}

OPT_ARG = {"--ref", "-m", "--message", "-F", "--file", "-C", "-c", "--reuse-message", "--reedit-message", "--author",
           "--date", "-t", "--template", "--format", "--sort", "--contains", "--no-contains", "--merged",
           "--no-merged", "--points-at", "-u", "--local-user", "--set-upstream-to", "--track"}


def positionals(rest):
    out, skip = [], False
    for a in rest:
        if skip:
            skip = False; continue
        if a.startswith("-"):
            skip = a in OPT_ARG
            continue
        out.append(a)
    return out


def git_writes(sub, rest):
    """GUARD_PY git_writes (486-556): what `git <sub> <rest>` writes of
    history/refs/index, named; None = read-only."""
    if any(a in ("-h", "--help") for a in rest):
        return None
    opts = [a for a in rest if a.startswith("-")]
    pos = positionals(rest)
    before = rest[:rest.index("--")] if "--" in rest else rest     # session 9: options end at `--`
    if sub in ("add", "stage", "rm", "mv", "clean") and any(
            a == "-n" or (a.startswith("--") and len(a) >= 4 and "--dry-run".startswith(a))
            or (a.startswith("-") and not a.startswith("--") and "n" in a[1:])
            for a in before):
        return None     # session 9 (O4): a dry run writes nothing (git's abbreviations --dry / --dr too)
    if sub == "update-index" and (any(a in ("--refresh", "--really-refresh") for a in before) and
                                  all(a in ("-q", "--refresh", "--really-refresh", "--ignore-missing", "--unmerged",
                                            "--ignore-submodules") or not a.startswith("-") for a in before)
                                  or before == ["--test-untracked-cache"]):
        return None     # session 9 (O5): a stat refresh, not a content write
    if sub == "am" and before and all(a.startswith("--show-current-patch") for a in before):
        return None     # session 9: a read
    if sub == "rerere" and not [a for a in before if not a.startswith("-")]:
        return "rerere"     # session 9: a bare rerere records resolutions in .git/rr-cache
    if sub == "commit":     # session 8: options before `--` only, and the last of --dry-run/--no-dry-run wins
        opts_ = []
        for i, a in enumerate(rest):
            if a == "--":
                break
            if i == 0 or rest[i - 1] not in OPT_ARG:
                opts_.append(a)
        dr = [a for a in opts_ if (a.startswith("--d") and len(a) >= 4 and "--dry-run".startswith(a))
              or (a.startswith("--no-d") and "--no-dry-run".startswith(a))]
        if dr and dr[-1].startswith("--d"):
            return None
    if sub in ALWAYS_WRITES:
        return sub
    if sub == "checkout":
        return "checkout" if rest else None
    if sub == "stash":
        return None if pos and pos[0] in ("list", "show") else "stash"
    if sub == "branch":
        opts, skip = [], False
        for a in rest:
            if skip:
                skip = False; continue
            if a.startswith("-"):
                opts.append(a)
                skip = a in OPT_ARG
        for o in opts:
            name = o.split("=", 1)[0]
            if name in ("--delete", "--force", "--move", "--copy", "--set-upstream-to", "--unset-upstream",
                        "--edit-description", "--track", "--no-track", "--create-reflog", "--set-upstream"):
                return "branch " + name
            if not o.startswith("--") and set(o[1:]) & set("dDfmMcCut"):
                return "branch " + o
        listing = ("-l", "--list", "--contains", "--no-contains", "--merged", "--no-merged", "--points-at",
                   "--show-current")
        if pos and not any(o.split("=", 1)[0] in listing for o in opts):
            return "branch <name>"
        return None
    if sub == "tag":
        names = [o.split("=", 1)[0] for o in opts]
        if any(n in ("-d", "--delete", "-a", "--annotate", "-s", "--sign", "-f", "--force", "-m", "--message",
                     "-F", "--file", "-u", "--local-user", "-e", "--edit") for n in names):
            return "tag"
        listing = any(n in ("-l", "--list", "-v", "--verify", "--contains", "--no-contains", "--points-at",
                            "--merged", "--no-merged") or re.fullmatch(r"-n\d*", n)
                      for n in names)
        return "tag" if pos and not listing else None
    first = pos[0] if pos else ""
    if sub == "worktree":
        return None if first in ("", "list") else "worktree " + first
    if sub == "notes" and first in ("add", "append", "copy", "edit", "merge", "prune", "remove"):
        return "notes " + first
    if sub == "replace":
        return None if not rest or any(o in ("-l", "--list") for o in opts) else "replace"
    if sub == "reflog" and first in ("expire", "delete", "drop"):
        return "reflog " + first
    if sub == "submodule" and first in ("add", "update", "init", "deinit", "sync", "set-branch", "set-url",
                                        "absorbgitdirs", "foreach"):
        return "submodule " + first
    if sub == "remote" and first in ("add", "remove", "rm", "rename", "set-url", "set-head", "set-branches",
                                     "prune", "update"):
        return "remote " + first
    if sub == "symbolic-ref" and ("-d" in opts or "--delete" in opts or len(pos) >= 2):
        return "symbolic-ref"
    if sub == "bisect" and first and first not in ("log", "view", "visualize", "help"):
        return "bisect " + first
    if sub == "sparse-checkout" and first and first != "list":
        return "sparse-checkout " + first
    if sub == "apply" and any(o in ("--index", "--cached", "-3", "--3way") for o in opts):
        return "apply --index"
    # session 8: object-store and rerere writes
    if sub == "hash-object" and any(o == "-w" or (o.startswith("-") and not o.startswith("--") and
                                                  "w" in o[1:].split("t")[0])
                                    for o in (rest[:rest.index("--")] if "--" in rest else rest)
                                    if o.startswith("-")):
        return "hash-object -w"     # session 9: options before `--`; in `-tw` the w is -t's value
    if sub == "rerere" and first in ("clear", "forget", "gc"):
        return "rerere " + first
    if sub == "bundle" and first == "unbundle":
        return "bundle unbundle"
    return None


PUSH_OPT_ARG = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}


def long_is(opt, *names):
    o = opt.split("=", 1)[0]
    return len(o) > 2 and any(n.startswith(o) for n in names)


MIRROR_CONFIG = re.compile(r"^remote\.[^=]+\.(mirror($|=(true|yes|on|-?[1-9][0-9]*)$)|push=[+:])", re.I)


def destructive_push(rest):
    """GUARD_PY destructive_push (567-592)."""
    pos, skip = [], False
    for a in rest:
        if skip:
            skip = False; continue
        if a.startswith("-") and a != "-":
            name = a.split("=", 1)[0]
            if name.startswith("--") and long_is(name, "--force", "--force-with-lease", "--mirror",
                                                 "--delete", "--prune"):
                return "git push " + name
            if not a.startswith("--"):
                for ch in a[1:]:
                    if ch == "o":
                        break
                    if ch in "fd":
                        return "git push -" + ch
            skip = a in PUSH_OPT_ARG
            continue
        pos.append(a)
    for ref in pos[1:]:
        if ref.startswith("+") and ref != "+":
            return "git push +<ref> (force)"
        if ref.startswith(":") and ref != ":":
            return "git push :<ref> (delete)"
    return None


def destructive_git(sub, rest):
    """GUARD_PY destructive_git (594-633)."""
    opts = [a for a in rest if a.startswith("-")]
    if sub in ("push", "send-pack"):
        return destructive_push(rest)
    if sub == "tag":
        skip = False
        for o in rest:
            if skip or not o.startswith("-") or o == "-":
                skip = False; continue
            skip = o in OPT_ARG
            if o.startswith("--") and long_is(o, "--delete", "--force"):
                return "git tag " + o.split("=", 1)[0]
            if not o.startswith("--"):
                for ch in o[1:]:
                    if ch in "muFn":
                        break
                    if ch in "df":
                        return "git tag -" + ch
        return None
    if sub == "update-ref" and any(r.startswith("refs/tags/") for r in positionals(rest)):
        return "git update-ref refs/tags/…"
    if sub == "reset" and any(o.startswith("--") and long_is(o, "--hard") for o in opts):
        return "git reset --hard"
    if sub == "clean":
        flags = ""
        for o in opts:
            if o.startswith("--"):
                continue
            for ch in o[1:]:
                if ch == "e":
                    break
                flags += ch
        force = "f" in flags or any(o.startswith("--") and long_is(o, "--force") for o in opts) \
            or any(re.match(r"(?i)clean\.requireforce=(false|no|off|0)$", c) for c in _G["configs"])
        dry = "n" in flags or any(o.startswith("--") and long_is(o, "--dry-run") for o in opts)
        dirs = "d" in flags
        if force and dirs and not dry:
            return "git clean -fd"
    return None


class State:
    """GUARD_PY State (635-645): the walk's cwd (and OLDPWD, the pushd stack),
    the repositories a `git init` in this command made, the aliases a
    `git config alias.*` in it defined."""

    def __init__(self, cwd, new_repos=None, aliases=None, vars_=None, oldpwd=None):
        self.cwd = cwd
        self.oldpwd = oldpwd
        self.dirs = []
        self.new_repos = set(new_repos or ())
        self.aliases = dict(aliases or {})
        # NEW (C1 stage 4, session 6): shell variables this command assigned
        # (`d=.git;`, `D=$PWD;`) — name → value, or None when the value is not
        # one the walk can name. Read by resolve_vars (cd and redirect targets).
        self.vars = dict(vars_ or {})
        self.git_config_env = False     # session 7: an `export GIT_CONFIG_*=…` in this command
        # session 8: the environment a git command inherits from this command
        # (`export`/`declare -x`, and a prefix on a shell/wrapper/eval that runs
        # it), namerefs (`declare -n R=D`), shell aliases (`alias c='…'`), and
        # whether the command's stdin names `.git` (a pipe source, a herestring)
        self.exported = {}
        self.namerefs = {}
        self.sh_aliases = {}
        self.stdin_git = False
        self.funcs = {}             # session 9 (F14): name -> (body node, its walk's data and text)
        self.func_depth = 0
        self.local_frames = []      # session 10: `local` names of the calls in progress (restored at return)
        self.pipe_literal = None    # session 10 (F4): the literal a pipe feeds this member, if any
        self.in_pipe = False        # this member reads a pipe (its stdin is the upstream's output)

    def child(self, cwd=None, unknown=False):
        """A subshell's state; `unknown` (C1 stage 4, G3): its cwd is not one
        the walk can name (chroot, systemd-run, ssh's remote shell)."""
        c = State(None if unknown else self.cwd if cwd is None else cwd, self.new_repos, self.aliases,
                  self.vars, None if unknown else self.oldpwd)
        c.git_config_env = self.git_config_env
        c.exported, c.namerefs, c.sh_aliases = dict(self.exported), dict(self.namerefs), dict(self.sh_aliases)
        c.stdin_git = self.stdin_git
        c.funcs, c.func_depth = self.funcs, self.func_depth
        c.pipe_literal, c.in_pipe = self.pipe_literal, self.in_pipe
        c.local_frames = self.local_frames
        return c

    def inherit(self, env):
        """A child state for a body this command runs (bash -c, eval, a
        wrapper's command): the prefix assignments reach it as environment."""
        c = self.child()
        c.exported.update({k: v for k, v in env.items() if not k.startswith("__")})
        for k, v in env.items():            # session 10: and as variables of the body's shell
            if not k.startswith("__"):
                c.vars[k] = v if "$" not in str(v) else None
        return c

    def save(self):
        return (self.cwd, self.oldpwd, list(self.dirs), dict(self.vars))

    def restore(self, saved):
        self.cwd, self.oldpwd, self.dirs, self.vars = saved[0], saved[1], list(saved[2]), dict(saved[3])


VAR_REF = re.compile(r"\$\{(!?)([A-Za-z_][A-Za-z0-9_]*|[0-9]+|[@*#])(?:\[([^\]]*)\])?"
                     r"((?::?[-=+?])[^}]*|#{1,2}[^}]*|%{1,2}[^}]*|/{1,2}[^}]*|:[^}]*|\^{1,2}|,{1,2})?\}"
                     r"|\$([A-Za-z_][A-Za-z0-9_]*|[0-9@*#])")
UNKNOWN_VAR = "$__unknown"
STDIN_MARK = "__XARGS_STDIN__"      # session 8: an argument xargs fills from stdin


def _param_op(v, op):
    """bash's parameter operations on a known value (session 8): # ## % %%
    / // :off[:len] ^^ ,, ^ ,. None when the walk cannot evaluate it."""
    try:
        if op.startswith("##") or op.startswith("#"):
            pat, longest = (op[2:], True) if op.startswith("##") else (op[1:], False)
            rng = range(len(v), -1, -1) if longest else range(0, len(v) + 1)
            for k in rng:
                if fnmatch.fnmatchcase(v[:k], pat):
                    return v[k:]
            return v
        if op.startswith("%%") or op.startswith("%"):
            pat, longest = (op[2:], True) if op.startswith("%%") else (op[1:], False)
            rng = range(0, len(v) + 1) if longest else range(len(v), -1, -1)
            for k in rng:
                if fnmatch.fnmatchcase(v[k:], pat):
                    return v[:k]
            return v
        if op.startswith("/"):
            allm = op.startswith("//")
            body = op[2:] if allm else op[1:]
            pat, _, rep_ = body.partition("/")
            anchor = ""
            if pat[:1] in ("#", "%") and not allm:      # `${X/#pat/r}` / `${X/%pat/r}` (session 9)
                anchor, pat = pat[0], pat[1:]
            tr = fnmatch.translate(pat)
            tr = tr[:-2] if tr.endswith(("\\Z", "\\z")) else tr      # 3.11 writes \Z, 3.14 \z
            if anchor == "#":
                tr = "^" + tr
            elif anchor == "%":
                tr = tr + "$"
            rx = re.compile(tr)
            return rx.sub(lambda m: rep_, v) if allm else rx.sub(lambda m: rep_, v, count=1)
        if op in ("^^", ",,", "^", ","):
            return {"^^": v.upper(), ",,": v.lower(), "^": v[:1].upper() + v[1:], ",": v[:1].lower() + v[1:]}[op]
        if op.startswith(":") and op[1:2] not in ("-", "=", "+", "?"):
            off, _, ln = op[1:].partition(":")
            off = int(off.strip() or 0)
            out = v[off:] if off >= 0 else v[off:]
            return out[:int(ln)] if ln.strip() else out
    except (ValueError, re.error):
        return None
    return None


def resolve_vars(text, st):
    """THE variable resolution of the walk (C1 stage 4, session 6; one path
    since session 7 — cd targets, redirect targets, rm targets and every
    GIT_DIR_WRITERS argument go through it): `text` with what the walk can
    name substituted. PWD/OLDPWD from its state; a name this command set
    (`D=…`, `export/declare/local/readonly D=…`, `D+=…`, `read`, `printf -v`,
    `a=(…)`/`a[N]=` as `${a[N]}`/`${a[@]}`/`${a[-1]}`, `${!ref}`, a nameref,
    the positionals `set --` / `bash -c '…' $0 $1` give). Session 8: `~+`/`~-`
    at the start; the default operators on a name the walk does not track
    (`${X:-d}` / `${X-d}` / `${X:=d}`: the hook's own value of X when set,
    else the default; `${X:+a}`); the parameter operations on a known value
    (_param_op). A tracked name the walk cannot name becomes `$__unknown`
    (never the hook's environment); any other `$NAME` is left for expand()."""
    if "$(pwd" in text or "`pwd" in text:      # session 9: $(pwd) is the walk's cwd
        cw = st.cwd if st.cwd is not None else UNKNOWN_VAR
        text = re.sub(r"\$\(pwd( -[LP])?\)|`pwd( -[LP])?`", lambda m: cw, text)
    if text.startswith("~+") and (len(text) == 2 or text[2] == "/"):
        text = (st.cwd if st.cwd is not None else UNKNOWN_VAR) + text[2:]
    elif text.startswith("~-") and (len(text) == 2 or text[2] == "/"):
        text = (st.oldpwd if st.oldpwd is not None else UNKNOWN_VAR) + text[2:]

    def val(name, idx=None):
        name = st.namerefs.get(name, name)
        if idx is not None:
            if idx in ("@", "*"):
                elems = sorted(((int(k[len(name) + 1:-1]), v) for k, v in st.vars.items()
                                if k.startswith(name + "[") and k[len(name) + 1:-1].isdigit()))
                if not elems:
                    return (st.vars[name], True) if name in st.vars else (None, False)
                if any(v is None for _, v in elems):
                    return None, True
                return " ".join(v for _, v in elems), True
            if idx.lstrip("-").isdigit():
                n = int(idx)
                if n < 0:
                    keys = [int(k[len(name) + 1:-1]) for k in st.vars
                            if k.startswith(name + "[") and k[len(name) + 1:-1].isdigit()]
                    if not keys:
                        return (None, name in st.vars)
                    n = max(keys) + 1 + n
                key = "%s[%d]" % (name, n)
                if key in st.vars:
                    return st.vars[key], True
                if n == 0 and name in st.vars:
                    return st.vars[name], True
                return None, name in st.vars or any(k.startswith(name + "[") for k in st.vars)
            return None, True
        if name == "PWD":
            return st.cwd, True
        if name == "OLDPWD":
            return st.oldpwd, True
        if name in st.vars:
            return st.vars[name], True
        if name in ("@", "*") and "1" in st.vars:
            ks = sorted(int(k) for k in st.vars if k.isdigit() and k != "0")
            vs = [st.vars[str(k)] for k in ks]
            return (None, True) if any(v is None for v in vs) else (" ".join(vs), True)
        return None, False

    def sub(m):
        if m.group(5) is not None:
            excl, name, idx, op = "", m.group(5), None, None
        else:
            excl, name, idx, op = m.group(1), m.group(2), m.group(3), m.group(4)
        if excl:
            ref, known = val(name)
            if not known:
                return m.group(0)
            if ref is None or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", ref):
                return UNKNOWN_VAR
            name = ref
        v, known = val(name, idx)
        if not known:
            if idx is not None:
                return m.group(0)
            env = _G["env"]
            if op and op[:2] in (":-", ":=") and name in env and env[name] != "":
                return env[name]
            if op and op[:1] in ("-", "=") and name in env:
                return env[name]
            if op and op[:2] in (":-", ":=") or op and op[:1] in ("-", "="):
                d = op[2:] if op[:1] == ":" else op[1:]
                return d if "$" not in d and "`" not in d else m.group(0)
            if op and op[:2] == ":+" or op and op[:1] == "+":
                if name in env and (env[name] != "" or op[:1] == "+"):
                    d = op[2:] if op[:1] == ":" else op[1:]
                    return d if "$" not in d else m.group(0)
                return "" if name not in env else m.group(0)
            return m.group(0)
        if v is None:
            return UNKNOWN_VAR
        if op:
            if op[:2] in (":-", ":=") or op[:1] in ("-", "="):
                d = op[2:] if op[:1] == ":" else op[1:]
                return d if (v == "" and op[:1] == ":" and "$" not in d) else v
            if op[:2] == ":+" or op[:1] == "+":
                d = op[2:] if op[:1] == ":" else op[1:]
                if "$" in d:
                    return UNKNOWN_VAR
                return d if (v != "" or op[:1] == "+") else ""
            if op[:2] == ":?" or op[:1] == "?":
                return v
            r = _param_op(v, op)
            return r if r is not None else UNKNOWN_VAR
        return v
    return VAR_REF.sub(sub, text)


def cd_target(tgt, st):
    """Where `cd TGT` goes (None: the walk cannot follow it). `-`, `~-`,
    `$OLDPWD`, `$OLDPWD/<rest>`, `${OLDPWD:-x}` are the previous directory
    (session 6, review G5); a variable this command assigned is its value."""
    t = str(tgt)
    if STDIN_MARK in t:
        return None         # session 10: a directory stdin names
    if t == "-":
        return st.oldpwd
    if t == "~-" or t.startswith("~-/"):
        if st.oldpwd is None:
            return None
        t = st.oldpwd + t[2:]
    elif "$" in t:
        t = resolve_vars(t, st)
    elif not getattr(tgt, "lit", True) and not getattr(tgt, "brace", False):
        return None     # session 8 (rule 5): a brace that expanded to ONE word is that literal
    return expand(t, st.cwd)


def _nonlit(words):
    return [w for w in words if not getattr(w, "lit", True)]


# Session 8 (rule 6): git configuration that RUNS a command, routes git to
# another repository or config, or redefines a command; and the environment
# variables git executes or reads its configuration through.
# Session 9 (O2): an EXPLICIT set of keys that run a command or reroute git
# (session 8's broad prefixes refused protocol.version, gpg.format, safe.*,
# http.sslVerify, submodule.recurse …).
EXEC_CONFIG_RE = re.compile(
    r"^(alias\.[^.]+|include\.[^.]+|includeif\..+|"
    r"core\.(pager|editor|sshcommand|fsmonitor|hookspath|askpass|gitproxy|worktree|bare)|"
    r"diff\.external|diff\..+\.command|diff\..+\.textconv|difftool\..+\.(cmd|path)|mergetool\..+\.(cmd|path)|merge\..+\.driver|"
    r"filter\..+\.(clean|smudge|process)|credential\.helper|credential\..+\.helper|sequence\.editor|"
    r"gpg\.program|gpg\..+\.program|uploadpack\..+|receive\..+|remote\..+\.(vcs|url|pushurl|uploadpack|receivepack)|"
    r"url\..+\.(insteadof|pushinsteadof)|pager\..+|interactive\.difffilter|trace2\..+target|"
    r"protocol\..+\.allow|protocol\.allow|http\.proxy|http\..+\.proxy|ssh\.variant|"
    r"remote\..+\.(mirror|push))$", re.I)
PROGRAM_CONFIG_RE = re.compile(r"^(core\.(pager|editor|sshcommand|askpass|fsmonitor)|pager\..*|sequence\.editor|"
                               r"interactive\.difffilter)$", re.I)
SAFE_PROGRAMS = {"cat", "true", "false", ":", "less", "more", "ssh", ""}
GIT_PATH_ENV = ("GIT_CONFIG_GLOBAL", "GIT_CONFIG", "GIT_CONFIG_SYSTEM", "HOME", "XDG_CONFIG_HOME", "GIT_DIR",
                "GIT_WORK_TREE", "GIT_EXEC_PATH", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CEILING_DIRECTORIES", "PATH")
GIT_EXEC_ENV = ("GIT_PAGER", "PAGER", "GIT_EDITOR", "EDITOR", "VISUAL", "GIT_SSH", "GIT_SSH_COMMAND",
                "GIT_EXTERNAL_DIFF", "GIT_ASKPASS", "SSH_ASKPASS", "GIT_SEQUENCE_EDITOR", "GIT_PROXY_COMMAND")


def _safe_program(value):
    """A value git would run that is a bare safe program (cat, less, true,
    `ssh -o …`, empty) — session 8, rule 6 (d)."""
    v = str(value).strip()
    if any(ch in v for ch in "$`;|&<>()\n\r") or v.startswith("!"):     # session 9 (F3): \n \r ( ) too
        return False
    try:
        ws = shlex.split(v)
    except ValueError:
        return False
    if ws and os.path.basename(ws[0]) == "ssh" and re.search(r"command|-J\b|ProxyJump", v, re.I):
        return False        # session 9: ssh -oProxyCommand=… / LocalCommand runs a command
    return not ws or os.path.basename(ws[0]) in SAFE_PROGRAMS


def config_key_refused(key, value=None):
    """Is `-c KEY=VALUE` (or a `git config` write of KEY) one that runs a
    command or reroutes git? A program-valued key with a bare safe program
    (`core.pager=cat`, fsmonitor true/false) is not."""
    k = str(key).strip()
    if not EXEC_CONFIG_RE.match(k):
        return False
    if value is not None and PROGRAM_CONFIG_RE.match(k):
        if k.lower() == "core.fsmonitor" and str(value).strip().lower() in ("true", "false", ""):
            return False
        return not _safe_program(value)
    return True


def git_env_refusal(genv):
    """Rule 6 (a), (b), (d) over the environment a git command runs with."""
    for k, v in genv.items():
        if k in GIT_CONFIG_ENV or k.startswith(GIT_CONFIG_ENV_PREFIXES):
            return ("git configuration injected on the command line (GIT_CONFIG_PARAMETERS / GIT_CONFIG_COUNT / "
                    "GIT_CONFIG_KEY_*); the guard cannot judge the alias")
        if k in GIT_PATH_ENV:
            return "git's configuration or lookup path is overridden on the command line (%s)" % k
        if k in GIT_EXEC_ENV and not _safe_program(v if v is not None else "$x"):
            return "%s names a program git runs; only a bare safe program (cat, less, true) is accepted" % k
    return None


def _brace_why(w, what):
    """The refusal cause for a word that holds a brace expansion (G1), or None."""
    if getattr(w, "brace", False):
        return ("%s holds a brace expansion ({a,b} or {a..b}) the shell expands at run time; "
                "the guard cannot judge what runs" % what)
    return None


def _config_write_refusal(rest):
    """`git config` that writes (a KEY VALUE pair, --unset*, --add,
    --replace-all, --remove-section/--rename-section, --edit) a key that runs a
    command or reroutes git — session 8, rule 6 (c). Reads stay allowed."""
    opts = [a for a in rest if a.startswith("-")]
    if any(o in ("--edit", "-e") for o in opts):
        return "git config --edit opens the configuration in an editor; the guard cannot judge what it writes"
    pos, skip = [], False
    for a in rest:
        if skip:
            skip = False; continue
        if a in ("-f", "--file", "--blob", "--type", "--default", "--comment"):
            skip = True; continue
        if a.startswith("-"):
            continue
        pos.append(str(a))
    if any(o.startswith(("--get", "--list", "-l")) or o in ("--show-origin", "--show-scope", "--name-only")
           for o in opts) and not any(o.startswith(("--unset", "--add", "--replace")) for o in opts):
        return None
    if len(pos) >= 2 and pos[0].lower().startswith("alias.") and \
            not any(o in ("--global", "--system", "-f", "--file", "--worktree") or o.startswith("--file=") for o in opts):
        return None     # this repository's alias: tracked (State.aliases) and judged where it is used
    if any(o in ("--remove-section", "--rename-section") or o.startswith("--unset") for o in opts):
        return None     # session 9 (O3): removing a key cannot inject one
    if len(pos) >= 2 and config_key_refused(pos[0], pos[1]):
        return "git config sets %s, a key that runs commands or reroutes git" % pos[0]
    return None


REMOTE_VERBS = {"ls-remote", "clone", "fetch", "pull", "push", "archive", "remote", "submodule", "bundle",
                "send-pack", "fetch-pack", "request-pull"}
REMOTE_EXEC_OPTS = ("--upload-pack", "--receive-pack", "--exec", "-u")
HELPER_URL = re.compile(r"^(ext|fd|[A-Za-z][A-Za-z0-9+.-]*)::", re.I)


def _remote_command_refusal(sub, rest):
    """Session 9: a remote that is a COMMAND (F4) — `ext::`/helper schemes
    (`hg::`, `fd::`, `file::` …), `--upload-pack`/`--receive-pack`/`--exec`/`-u`
    on any verb that takes a remote — and difftool's command-line tool (F5)."""
    rest = [str(a) for a in rest]
    if sub in REMOTE_VERBS:
        for j, a in enumerate(rest):
            n = a.split("=", 1)[0]
            if n in REMOTE_EXEC_OPTS and not (n == "-u" and sub not in ("clone", "ls-remote")):
                v = a.split("=", 1)[1] if "=" in a else (rest[j + 1] if j + 1 < len(rest) else "")
                if not _safe_program(v) and not re.fullmatch(r"(git-)?(upload|receive)-pack|git-upload-archive", v):
                    return "git %s %s runs a command on the remote side; the guard cannot judge it" % (sub, n)
            val = a.split("=", 1)[1] if a.startswith("--remote=") else a
            if HELPER_URL.match(val) and not val.lower().startswith(("http::", "https::")):
                return "git %s names a remote helper (%s) that runs a command; the guard cannot judge it" \
                    % (sub, val.split("::", 1)[0] + "::")
    if sub == "difftool":
        for j, a in enumerate(rest):
            n = a.split("=", 1)[0]
            if n.startswith(("-x", "-t")) and len(n) > 2 and not n.startswith("--"):
                a, n = n[:2] + "=" + a[2:], n[:2]       # session 9: `-x'cmd'` glued
            if n in ("-x", "--extcmd", "-t", "--tool"):
                v = a.split("=", 1)[1] if "=" in a else (rest[j + 1] if j + 1 < len(rest) else "")
                if n in ("-t", "--tool") and re.fullmatch(r"[A-Za-z0-9_.-]+", v) and "/" not in v:
                    continue        # a configured tool's NAME (its command is config: O8)
                if not _safe_program(v) or n in ("-x", "--extcmd") and v.strip() not in ("cat", "true", "false", ":"):
                    return "git difftool %s runs a command; the guard cannot judge it" % n
    return None


def _apply_fake_ancestors(rest):
    rest = [str(a) for a in rest]
    before = rest[:rest.index("--")] if "--" in rest else rest
    outs = []
    for j, a in enumerate(before):
        n, eq, v = a.partition("=")
        if n.startswith("--b") and len(n) > 3 and "--build-fake-ancestor".startswith(n):
            outs.append(v if eq else (before[j + 1] if j + 1 < len(before) else ""))
    return [o for o in outs if o]

def _git_output_paths(sub, rest):
    """The file a git command writes outside the repository's own machinery
    (session 8, rule 4): archive -o, bundle create FILE, format-patch -o."""
    rest = [str(a) for a in rest]
    if sub == "archive":
        return _outputs(rest, ("-o", "--output")) + [a.split("=", 1)[1] for a in rest if a.startswith("--output=")]
    if sub == "bundle" and rest[:1] == ["create"] and len(rest) > 1:
        return rest[1:2]
    if sub == "apply":      # session 9 (F1): where the patched paths land
        before = rest[:rest.index("--")] if "--" in rest else rest
        if any(a in ("--check", "--stat", "--numstat", "--summary") for a in before) and "--apply" not in before:
            return []       # nothing is written
        outs = []
        for j, a in enumerate(before):
            n, eq, v = a.partition("=")
            if n.startswith("--di") and "--directory".startswith(n):
                outs.append(v if eq else (before[j + 1] if j + 1 < len(before) else ""))
        return [o for o in outs if o]

    if sub == "format-patch":
        return _outputs(rest, ("-o", "--output-directory")) + \
            [a.split("=", 1)[1] for a in rest if a.startswith("--output-directory=")]
    return []


def check_git(words, st, env, depth):
    """GUARD_PY check_git (647-749). C1 (row 1300), under the loop: a
    subcommand word, a `-c` value, or an argument of a subcommand that can
    write, that is not a plain literal cannot be judged; a bare `git` fed its
    arguments by xargs neither. Session 10: a positional a function call bound
    is that literal."""
    args = [W(resolve_vars(str(a), st)) if (not getattr(a, "lit", True) and
                                            re.fullmatch(r"\$\{?[0-9]\}?", str(a)) and
                                            "$" not in resolve_vars(str(a), st)) else a for a in words[1:]]
    gdir, cdir, configs, i = env.get("GIT_DIR"), st.cwd, [], 0
    if env.get("__CWD__"):
        cdir = expand(env["__CWD__"], cdir)
    if env.get("__NOCWD__"):
        cdir = None
    while i < len(args):
        a = args[i]
        if _G["loop"] and a.startswith("-c") and len(a) > 2 and not a.startswith("--"):
            a, args = W("-c"), list(args[:i]) + [W("-c"), W(a[2:], getattr(a, "lit", True))] + list(args[i + 1:])
        if _G["loop"] and (a == "--config-env" or (a.startswith(("--config-env=", "--exec-path="))
                                                   and a not in ("--exec-path=",))):
            raise Unjudged("git's configuration or lookup path is overridden on the command line (%s)"
                           % a.split("=", 1)[0])
        if a in GIT_OPT_WITH_ARG and i + 1 < len(args):
            v = args[i + 1]
            if a == "-c" and _G["loop"]:      # session 8 (rule 6 c); an alias is expanded and judged below
                k_, _eq, v_ = str(v).partition("=")
                if not k_.lower().startswith("alias.") and config_key_refused(k_, v_ if _eq else ""):
                    raise Unjudged("git -c %s runs a command or reroutes git; the guard cannot judge it" % k_)
            if a == "-C":
                cdir = expand(v, cdir) if getattr(v, "lit", True) else None
            elif a == "-c":
                if _G["loop"] and not getattr(v, "lit", True):
                    raise Unjudged(_brace_why(v, "a git -c value") or "a git -c value is not a literal")
                configs.append(v)
            elif a == "--git-dir":
                gdir = v if getattr(v, "lit", True) else "$unknown"
            i += 2; continue
        if a.startswith("--git-dir="):
            gdir = a.split("=", 1)[1] if getattr(a, "lit", True) else "$unknown"; i += 1; continue
        if a in ("--version", "--help", "-h", "-v"):
            return
        if a.startswith("-"):
            if _G["loop"] and not getattr(a, "lit", True):
                raise Unjudged(_brace_why(a, "a git option") or "a git option is not a literal")
            i += 1; continue
        break
    if i >= len(args):
        if _G["loop"] and env.get("__XARGS__"):
            raise Unjudged("xargs gives git its subcommand")
        return
    sub, rest = args[i], args[i + 1:]
    if _G["loop"]:      # session 7: a placeholder or injected configuration in the subcommand's place
        repl = env.get("__XARGS_REPL__")
        if STDIN_MARK in sub or (repl and repl in sub):
            raise Unjudged("xargs gives git its subcommand (the git subcommand is not a literal); the guard "
                           "cannot judge what runs")
        if st.git_config_env or any(k in GIT_CONFIG_ENV or k.startswith(GIT_CONFIG_ENV_PREFIXES) for k in env):
            raise Unjudged("git configuration injected on the command line (GIT_CONFIG_PARAMETERS / "
                           "GIT_CONFIG_COUNT / GIT_CONFIG_KEY_*); the guard cannot judge the alias")
        genv = dict(st.exported)
        genv.update({k: v for k, v in env.items() if not k.startswith("__")})
        if sub in ALWAYS_WRITES or sub in KNOWN_SUBS:      # the write rule judges GIT_DIR for a builtin
            genv.pop("GIT_DIR", None)
            genv.pop("GIT_WORK_TREE", None)
        why = git_env_refusal(genv)
        if why:
            raise Unjudged(why)
        why = _remote_command_refusal(sub, rest)       # session 9 (F4, F5)
        if why:
            raise Unjudged(why)
        if sub == "config":         # session 8: a config write that runs commands or reroutes git
            why = _config_write_refusal(rest)
            if why:
                raise Unjudged(why)
        out_ = _git_output_paths(sub, rest)
        if sub == "apply":      # session 9 (F1): --directory is relative to the worktree's top, not the cwd
            top_ = protected()[0]
            out_ = [o if os.path.isabs(resolve_vars(o, st)) or not top_ else os.path.join(top_, o) for o in out_]
            before_ = [str(a) for a in (rest[:rest.index("--")] if "--" in rest else rest)]
            checking = any(a in ("--check", "--stat", "--numstat", "--summary") for a in before_) and \
                "--apply" not in before_
            unsafe = [a for a in before_ if a in ("--unsafe-paths", "--no-unsafe-paths")]
            unsafe = bool(unsafe) and unsafe[-1] == "--unsafe-paths"
            dirs_ = [o for o in out_ if not o.endswith(("index",))] if out_ else []
            last = out_[-1:] if out_ else []    # git uses the last --directory
            if not checking:
                for o in last:
                    r_ = expand(resolve_vars(o, st), st.cwd)
                    if r_ is None:
                        if unsafe:
                            raise Unjudged("git apply --unsafe-paths into a directory the guard cannot resolve")
                        continue
                    inside = _under(os.path.realpath(r_), os.path.realpath(top_)) if top_ else False
                    if (unsafe or inside) and (contains_git_dir(r_, st) or writes_git_dir(r_, st)):
                        raise Deny("loop", "git apply --directory=%s (this repository's .git)" % o)
                if unsafe and not last:
                    raise Unjudged("git apply --unsafe-paths may write anywhere, this repository's .git included; "
                                   "the guard cannot judge where")
            out_ = _apply_fake_ancestors(rest)      # the directories are judged above
        for o in out_:
            if writes_git_dir(o, st):
                raise Deny("loop", "git %s … %s" % (sub, o))
    if _G["loop"] and not getattr(sub, "lit", True):
        raise Unjudged(_brace_why(sub, "the git subcommand")
                       or "the git subcommand is not a literal; the guard cannot judge what runs")
    if _G["loop"] and depth >= 4 and sub not in ALWAYS_WRITES and sub not in KNOWN_SUBS and \
            (any(c.lower().startswith(("alias." + sub + "=").lower()) for c in configs) or sub in st.aliases):
        raise Unjudged("a chain of git aliases deeper than the guard follows")
    if depth < 4 and not (sub.lower() in ALWAYS_WRITES or sub.lower() in KNOWN_SUBS) \
            and not (sub in ALWAYS_WRITES or sub in KNOWN_SUBS):     # session 8: a builtin is never aliased
        alias = None
        for c in configs:      # session 9 (F6): git matches the section and the name case-insensitively
            ck, eq_, cv = c.partition("=")
            if eq_ and ck.lower() == ("alias." + sub).lower():
                alias = cv
        if alias is None:
            alias = st.aliases.get(sub)
        if alias is None and cdir is not None and os.path.isdir(cdir) and sub not in ALWAYS_WRITES \
                and sub not in KNOWN_SUBS:
            alias = git_out(["config", "--get", "alias." + sub], cdir)
        if alias:
            if alias.startswith("!"):
                check_text(alias[1:] + " " + " ".join(shlex.quote(r) for r in rest), st.child(cdir), depth + 1)
                return
            try:
                exp = shlex.split(alias)
            except ValueError:
                exp = alias.split()
            check_git([W("git")] + list(args[:i]) + [W(x) for x in exp] + list(rest), st, env, depth + 1)
            return
    _G["configs"][:] = configs
    bad = destructive_git(sub, rest)
    if not bad and sub == "push" and any(MIRROR_CONFIG.match(c) for c in configs):
        bad = "git -c remote.<name>.mirror/push=+… push"
    if bad:
        raise Deny("destructive", bad)
    if sub == "init":
        tgt = next((r for r in rest if not r.startswith("-")), ".")
        st.new_repos.add(expand(tgt, cdir) if getattr(tgt, "lit", True) else None)
        return
    if sub == "config":
        vals = [r for r in rest if not r.startswith("-")]
        if len(vals) >= 2 and vals[0].startswith("alias."):
            st.aliases[vals[0][len("alias."):]] = " ".join(vals[1:])
    if not _G["loop"]:
        return
    if sub in ("push", "send-pack") or (sub == "subtree" and "push" in rest):
        raise Deny("loop", "git " + sub)
    what = git_writes(sub, rest)
    if not what and sub == "subtree" and set(rest) & {"add", "merge", "pull", "split"}:
        what = "subtree"
    if not what:
        if sub not in READ_ONLY_SUBS and _nonlit(rest):
            raise Unjudged(_brace_why(_nonlit(rest)[0], "an argument of git %s" % sub)
                           or "an argument of git %s is not a literal; the guard cannot judge what it writes" % sub)
        return
    kind = "remote" if sub in ("fetch", "pull") or what in ("remote update", "remote prune") else "loop"
    what = "git " + what
    proj = project()
    if gdir:
        gdir = resolve_vars(str(gdir), st)      # session 8: the walk's PWD, not the hook process's
        target = expand(gdir, cdir if cdir is not None else "/")
        tc = common_dir(target) if target else None
        if target and os.path.isdir(target) and tc is None:
            tc = os.path.realpath(target)
        if proj and tc and tc != proj:
            return
        raise Deny(kind, what)
    if cdir is None:
        if None in st.new_repos:
            return
        raise Deny(kind, what)
    top = os.path.dirname(proj) if proj and os.path.basename(proj) == ".git" else None
    for r in st.new_repos:
        if not r or not (cdir == r or cdir.startswith(r.rstrip("/") + "/")):
            continue
        rr = os.path.realpath(r)
        if top and (top == rr or top.startswith(rr.rstrip("/") + "/")) and \
                (os.path.realpath(cdir) == top or os.path.realpath(cdir).startswith(top.rstrip("/") + "/")):
            continue
        return
    c = common_dir(cdir)
    if proj is not None and c != proj:
        return
    raise Deny(kind, what)


def protected():
    """GUARD_PY protected (751-767)."""
    if not _G["project"]:
        project()
    if not _G["protected"]:
        top, gits = None, set()
        art = _G["env"].get("PHASEKIT_ARTIFACTS_DIR")
        for d in ([os.path.dirname(art.rstrip("/"))] if art else []) + [_G["env"].get("CLAUDE_PROJECT_DIR"), _G["start"]]:
            if d and os.path.isdir(d):
                top = git_out(["rev-parse", "--show-toplevel"], d)
                if top:
                    g = git_out(["rev-parse", "--absolute-git-dir"], d)
                    gits = {os.path.realpath(x) for x in (g, _G["project"][0], os.path.join(top, ".git")) if x}
                    top = os.path.realpath(top)
                    break
        _G["protected"].append((top, gits))
    return _G["protected"][0]


def _under(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


UNSET_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::?-)?\}|\$([A-Za-z_][A-Za-z0-9_]*)")
SHELL_SET = {"RANDOM", "HOSTNAME", "UID", "EUID", "PPID", "BASHPID", "SECONDS", "EPOCHSECONDS",
             "EPOCHREALTIME", "OSTYPE", "MACHTYPE", "HOSTTYPE", "BASH", "BASH_VERSION", "LINENO",
             "SRANDOM", "GROUPS", "HISTFILE", "IFS", "PS1", "PS2", "PS4", "SHELLOPTS", "BASHOPTS",
             "OPTIND", "OPTARG", "REPLY", "PIPESTATUS", "FUNCNAME", "DIRSTACK", "COLUMNS", "LINES"}
MAY_BIND = re.compile(r"(^|[\s;&|(])(source|\.|eval|select|getopts|read|mapfile|readarray)(?=[\s;&|)]|$)|printf\s+-v")


def empty_unset(w, st):
    """GUARD_PY empty_unset (780-811)."""
    text = _G["cmd"]

    def bound(name):
        if name in os.environ:
            return True
        for k in range(1, len(name) + 1):
            n = name[:k]
            if n in os.environ or re.search(r"(^|[\s;&|(])" + re.escape(n) + r"=", text) \
                    or re.search(r"\b(for|local|declare|export|readonly|typeset)\b[^;&|]*\b" + re.escape(n) + r"\b",
                                 text):
                return True
        return False

    def sub(m):
        name = m.group(1) or m.group(2)
        if name in ("PWD", "OLDPWD"):
            v = st.cwd if name == "PWD" else st.oldpwd
            return v if v else "$__unknown"
        if name == "__unknown":
            return m.group(0)       # session 7: resolve_vars' mark for a value the walk cannot name
        if name in SHELL_SET or MAY_BIND.search(text) or bound(name):
            return m.group(0)
        return ""
    out = UNSET_VAR.sub(sub, w)
    if out != w and "$" not in out and not out.startswith("/"):
        return w
    return out


def rm_destroys_repo(words, st):
    """GUARD_PY rm_destroys_repo (813-864)."""
    flags, targets, ended = set(), [], False
    for a in words[1:]:
        if not ended and a == "--":
            ended = True; continue
        if not ended and a.startswith("--"):
            flags |= {"r"} if len(a) > 2 and "--recursive".startswith(a) else set()
            continue
        if not ended and a.startswith("-") and a != "-":
            flags |= set(a[1:].lower()); continue
        targets.append(a)
    if "r" not in flags:
        return None
    top, gits = protected()
    if not top:
        return None
    for t in targets:
        raw = t
        if str(t) == "":
            continue        # session 10: `rm -rf ""` removes nothing
        if "$(" in str(t) or "`" in str(t):
            # session 10 (F7): `rm -rf $(echo .git)` — a literal substitution is what it prints
            t = _subst_literal(str(t), st)
            if t is None:
                if _G["loop"]:
                    raise Unjudged("a recursive rm target is a command substitution; the guard cannot judge it")
                continue
            for t1 in t.split() or [t]:
                hit = rm_destroys_repo([W("rm"), W("-r"), W(t1)], st)
                if hit:
                    return hit
            continue
        t = resolve_vars(t, st)     # session 7: the walk's one variable resolution (review G5/G4 root cause)
        t = empty_unset(t, st)
        t = t.rstrip("/") or t
        glob = any(c in t for c in "*?[")
        base = os.path.basename(t.rstrip("/")) if glob else None
        path = expand(os.path.dirname(t) or "." if glob else t, st.cwd)
        if path is None:
            # NEW (C1 stage 4, session 6, review G5): with the walk's cwd lost
            # (`cd $D`, a cd it cannot follow), a relative `.git` or glob target
            # may be this repository's — refused, as G4's unknown-cwd arm.
            if st.cwd is None and "$" not in t and not t.startswith(("/", "~")) and \
                    (".git" in t.split("/") or glob):
                return "rm -r " + t + " (from a directory the guard cannot follow: it may be this repository's)"
            continue
        if glob and any(ch in os.path.dirname(t) for ch in "*?["):
            # session 9 (F12): a glob above the last component (`../*/.git`,
            # `../pro*/.git`, `*/.git`) — judged by what it matches on disk
            import glob as _globmod
            full = t if os.path.isabs(t) else os.path.join(st.cwd or "/", t)
            for mt in _globmod.glob(full)[:64]:
                hit = rm_destroys_repo([W("rm"), W("-r"), W(mt)], st)
                if hit:
                    return "rm -r " + t + hit[hit.index(" ("):] if " (" in hit else hit
            continue
        if glob:
            path = os.path.realpath(path)
            if path == top and (base in ("*", "./*") or (base.startswith(".") and fnmatch.fnmatchcase(".git", base))):
                return "rm -r " + t + " (this repository)"
            if path != top and _under(top, path):
                comp = os.path.relpath(top, path).split(os.sep)[0]
                if fnmatch.fnmatchcase(comp, base) and (base.startswith(".") or not comp.startswith(".")):
                    return "rm -r " + t + " (a directory above this repository)"
            continue
        if os.path.islink(path) and not raw.endswith("/"):
            continue
        path = os.path.realpath(path)
        if _under(top, path):
            return "rm -r " + t + " (this repository's root)"
        for g in gits:
            if path == g or _under(path, os.path.join(g, "objects")) or _under(path, os.path.join(g, "refs")):
                return "rm -r " + t + " (this repository's .git)"
    return None


POSITIONAL_SPREAD = ("$@", "${@}", "$*", "${*}")


def _spread_positionals(words, st):
    """`"$@"` / `$*` as whole words become the bound positionals, one word
    each (session 10); unbound ones stay as written (the old rules judge them)."""
    if not any(str(w) in POSITIONAL_SPREAD[:2] or (k == 0 and str(w) in POSITIONAL_SPREAD)
               for k, w in enumerate(words)):
        return words
    keys = sorted((int(k) for k in st.vars if k.isdigit() and k != "0"))
    if not keys or any(st.vars[str(k)] is None for k in keys):
        return words
    out = []
    for i_, w in enumerate(words):
        if str(w) in POSITIONAL_SPREAD[:2] or (i_ == 0 and str(w) in POSITIONAL_SPREAD):
            out.extend(W(st.vars[str(k)], STDIN_MARK not in st.vars[str(k)]) for k in keys)
        else:
            out.append(w)
    return out


def _subst_literal(text, st):
    """Session 10: `$(…)` / `` `…` `` parts of a word replaced by what a
    literal echo/printf (or `pwd`) prints; None when one is not literal."""
    out, i = [], 0
    while i < len(text):
        if text.startswith("$(", i) and not text.startswith("$((", i):
            depth_, j = 0, i + 1
            while j < len(text):
                if text[j] == "(":
                    depth_ += 1
                elif text[j] == ")":
                    depth_ -= 1
                    if depth_ == 0:
                        break
                j += 1
            inner = text[i + 2:j]
        elif text[i] == "`":
            j = text.find("`", i + 1)
            if j < 0:
                return None
            inner = text[i + 1:j]
        else:
            out.append(text[i])
            i += 1
            continue
        if inner.strip() in ("pwd", "pwd -P", "pwd -L"):
            if st.cwd is None:
                return None
            out.append(st.cwd)
        else:
            lo = _literal_output(inner, st) if inner.strip() else ""
            if lo is None:
                return None
            out.append(lo.rstrip("\n"))
        i = j + 1
    return "".join(out)


def check_words(words, herestrings, st, depth):
    """GUARD_PY check_words (866-987). `herestrings` are the command's <<<
    words (the old lexer carried them as marked words). C1 (row 1300), under
    the loop: a command word that is not a plain literal — `$G`, `${GIT:-git}`,
    `$(which git)`, `git$(true)` — is judged as git when a git subcommand
    follows (the v0.18.3 rule, now seeing the whole word) and is otherwise
    refused: the guard cannot judge what runs."""
    # session 10 (F3): "$@" / $* / "${@}" spread the positionals the walk bound (a function call)
    words = _spread_positionals(list(words), st)
    bypass_funcs = bool(words) and os.path.basename(str(words[0])) in ("command", "builtin")
    env = {}
    words = unwrap(list(words), env)
    if not words:
        return
    if env.get("__NOCWD__"):
        st = st.child(unknown=True)
    if not getattr(words[0], "lit", True) and re.fullmatch(r"\$\{?[0-9]\}?", str(words[0])):
        # session 10 (F3): a POSITIONAL command word a function call bound (`"$1" status`);
        # any other variable as the command word stays refused (row 1300)
        r0 = resolve_vars(str(words[0]), st)
        if "$" not in r0 and "`" not in r0 and STDIN_MARK not in r0 and r0.strip() and " " not in r0.strip():
            words = [W(r0.strip())] + list(words[1:])
    envx = {k: resolve_vars(str(v), st) for k, v in env.items() if not k.startswith("__")}
    if os.path.basename(words[0]) in SHELLS and _syntax_check_only(words):
        return      # session 8: `bash -n` / `sh -n` parses and runs nothing
    if _G["loop"]:
        _script_file_arg(words, st, envx, depth)    # session 9 (F9): <(…) and /dev/fd/N scripts
    if (os.path.basename(words[0]) in STDIN_SHELLS and not any(
            w == "-c" or (w.startswith("-") and not w.startswith("--") and "c" in w[1:]) for w in words[1:])) \
            or (words[0] in (".", "source") and words[1:2] in (["/dev/stdin"], ["-"], [], ["/dev/fd/0"])):
        for h in herestrings:
            check_text(h, st.inherit(envx), depth + 1)
    w0 = words[0]
    b = os.path.basename(w0)
    if _G["loop"] and STDIN_MARK in w0 and st.pipe_literal is None:     # session 8 (rule 2)
        raise Unjudged("the command comes from stdin (xargs fills the command word); the guard cannot judge it")
    if b in st.funcs and not bypass_funcs and (st.func_depth >= 2 or depth >= MAX_DEPTH):
        # beyond the walk's depth: the body judged with the positionals unknown (session 10)
        body, data, text = st.funcs[b]
        deep = st.child()
        for k in [str(i) for i in range(1, 10)]:
            deep.vars[k] = None
        deep.func_depth = st.func_depth + 1
        if depth < MAX_DEPTH + 2:
            _Walk(data, depth + 1, text).stmt(body, deep)
        return
    if b in st.funcs and not bypass_funcs and st.func_depth < 2 and depth < MAX_DEPTH:
        # session 9 (F14): the body again with the call's literal arguments as $1 $2 … (two levels)
        # A function runs in the CALLER's shell: its cd, export and assignments persist;
        # only the positionals are the call's (restored after).
        body, data, text = st.funcs[b]
        newpos = {}
        for n, a in enumerate(words[1:], 1):        # the call's arguments, in the CALLER's positionals
            t = str(a)
            if "$(" in t or "`" in t:
                t = _subst_literal(t, st) or t      # session 10: `f "$(echo .git)"`
            t = resolve_vars(t, st)
            newpos[str(n)] = None if ("$" in t and STDIN_MARK not in t) else t
        saved_pos = {k: v for k, v in st.vars.items() if k.isdigit() and k != "0"}
        for k in saved_pos:
            del st.vars[k]
        st.vars.update(newpos)
        st.exported.update(envx)
        st.func_depth += 1
        st.local_frames.append({})
        try:
            _Walk(data, depth + 1, text).stmt(body, st)
        finally:
            st.func_depth -= 1
            for n_, (had, v_) in st.local_frames.pop().items():
                if had:
                    st.vars[n_] = v_
                else:
                    st.vars.pop(n_, None)
            for k in [k for k in st.vars if k.isdigit() and k != "0"]:
                del st.vars[k]
            st.vars.update(saved_pos)
        return
    if b in st.sh_aliases and depth < MAX_DEPTH:    # session 8: a shell alias this command defined
        check_text(st.sh_aliases[b] + " " + " ".join(shlex.quote(str(w)) for w in words[1:]),
                   st.inherit(envx), depth + 1)
        return
    if b == "shred":
        raise Deny("destructive", "shred")
    if b == "rm":
        hit = rm_destroys_repo(words, st)
        if hit:
            raise Deny("destructive", hit)
        if _G["loop"] and _recursive_rm(words) and any(_stdin_target(w, st) for w in words[1:]):
            raise Unjudged("the targets of a recursive rm come from stdin (xargs); the guard cannot judge them")
        # C1 stage 4, G1 → session 9 (O1): a recursive rm's brace-expanded
        # targets are each judged above, as bash expands them; a brace whose
        # expansion the guard could not compute is still refused.
        if _G["loop"] and any(getattr(w, "brace", False) and getattr(w, "alts", "x") is None for w in words[1:]) \
                and _recursive_rm(words):
            raise Unjudged(_brace_why(next(w for w in words[1:] if getattr(w, "brace", False)), "an rm target"))
    if b in ("cd", "pushd", "popd"):
        prev = st.cwd
        tgt = next((w for w in words[1:] if not w.startswith("-") and not w.startswith("+")), None)
        if b == "popd":
            st.cwd = st.dirs.pop() if st.dirs else None
        elif "-" in words[1:]:
            st.cwd = st.oldpwd
        elif tgt is None:
            st.cwd = os.path.expanduser("~") if b == "cd" else None
        else:   # C1 stage 4 (G5, session 6): ~-, $OLDPWD…, assigned names (cd_target)
            targets = [w for w in words[1:] if not w.startswith("-") and not w.startswith("+")]
            if len(targets) > 1 and b == "cd":
                pass        # session 8: bash refuses `cd a b` (too many arguments): the cwd stays
            else:
                st.cwd = cd_target(tgt, st)
        if b == "pushd":
            st.dirs.append(prev)
        st.oldpwd = prev
        return
    lit0 = getattr(w0, "lit", True)
    if _G["loop"] and getattr(w0, "brace", False):
        raise Unjudged(_brace_why(w0, "the command word"))
    if b == "trap":
        _check_trap(words, st, depth)
        return
    if b == "git":
        check_git(words, st, env, depth)
        if _G["loop"] and not lit0:
            raise Unjudged("command word is not a literal; the guard cannot judge what runs")
        return
    k = 1
    while k < len(words) and words[k].startswith("-"):
        k += 2 if words[k] in GIT_OPT_WITH_ARG else 1
    if _G["loop"] and ("$" in w0 or "`" in w0 or not lit0) and k < len(words) \
            and (words[k] in KNOWN_SUBS or words[k] in ALWAYS_WRITES):
        check_git([W("git")] + list(words[1:]), st, env, depth)
        if lit0:
            return
    if _G["loop"] and not lit0:
        raise Unjudged("command word is not a literal; the guard cannot judge what runs")
    if _G["loop"] and b == "pee":      # session 9 (F7): each argument is a command line pee runs
        for a in words[1:]:
            if not str(a).startswith("-"):
                check_text(str(a), st.inherit(envx), depth + 1)
    if _G["loop"] and b in ("cp", "mv", "rsync", "install", "ln"):
        _replaces_git(b, words, st)
    if _G["loop"] and b in GIT_DIR_WRITERS:
        for t in GIT_DIR_WRITERS[b](words[1:]):
            for t1 in _split_expanded(t, st):
                if STDIN_MARK in t1:
                    if _stdin_target(t1, st) and (st.stdin_git or cwd_in_git(st) or
                                                  b in ("rm", "rmdir") and _recursive_rm(words)):
                        raise Unjudged("%s's targets come from stdin, which names .git; the guard cannot judge "
                                       "them" % b)
                    if _stdin_target(t1, st):
                        continue        # a bare stdin target, stdin not naming .git: not judged
                    # a literal path around the stdin part (`.git/{}`) is judged as written
                if writes_git_dir(t1, st):
                    raise Deny("loop", "%s … %s" % (b, t))
        for t in words[1:]:     # session 8: a brace alternative that names .git, in any position
            if getattr(t, "brace", False) and writes_git_dir(t, st):
                raise Deny("loop", "%s … %s" % (b, t))
    if _G["loop"] and b in ("chmod", "chown", "chgrp", "chattr", "setfacl") and \
            any(str(w) in ("-R", "--recursive") or (str(w).startswith("-") and not str(w).startswith("--")
                                                     and "R" in str(w)[1:]) for w in words[1:]):
        for t in GIT_DIR_WRITERS[b](words[1:]):
            if contains_git_dir(t, st):
                raise Deny("loop", "%s -R … %s (it contains .git)" % (b, t))
    if _G["loop"] and b == "mv":
        hit = rm_destroys_repo([W("rm"), W("-r")] + _file_args(words[1:], ("-S", "--suffix", "-t",
                                                                           "--target-directory"))[:-1], st)
        if hit and not _t_dirs(words[1:]):
            raise Deny("destructive", "mv" + hit[len("rm -r"):])
    if _G["loop"] and b == "rsync" and "--remove-source-files" in words:
        for t in _file_args(words[1:], ("-e", "--rsh", "--exclude", "--include", "--filter", "-f"))[:-1]:
            if writes_git_dir(t, st):
                raise Deny("loop", "rsync --remove-source-files … %s" % t)

    if b.startswith("git-") and len(b) > 4:
        check_git([W("git"), W(b[4:])] + list(words[1:]), st, env, depth)
        return
    if b in SHELLS:
        j = 1
        while j < len(words) and words[j][:1] in ("-", "+"):
            flag = words[j]
            if flag in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
                j += 2; continue
            if not flag.startswith("--") and "c" in flag[1:]:
                if j + 1 < len(words):
                    if _G["loop"] and STDIN_MARK in words[j + 1] and st.pipe_literal is None and \
                            str(words[j + 1]).strip() .startswith(STDIN_MARK):
                        raise Unjudged("the shell's script comes from stdin (xargs); the guard cannot judge it")
                    body_ = words[j + 1]
                    if not getattr(body_, "lit", True) and "$" in str(body_):
                        r_ = resolve_vars(str(body_), st)       # session 10: the OUTER shell expanded it
                        if "$" not in r_ or r_ != str(body_):
                            words = list(words)
                            words[j + 1] = W(r_, "$" not in r_)
                    child = st.inherit(envx)
                    for k in [k for k in child.vars if k.isdigit()]:
                        del child.vars[k]
                    for n, a in enumerate(words[j + 2:]):     # session 8: `bash -c '…' $0 $1 …`
                        t = resolve_vars(str(a), st)
                        child.vars[str(n)] = None if ("$" in t and STDIN_MARK not in t) else t
                    check_text(words[j + 1], child, depth + 1)
                return
            j += 1
        return
    if b == "eval":
        rw = _resolved_words(words[1:], st)
        if rw is not None and any(not getattr(w, "lit", True) for w in words[1:]):
            words = [words[0]] + rw         # session 10: `eval "$1"` in a call
        if envx:
            check_text(" ".join(words[1:]), st.inherit(envx), depth + 1)
        else:
            check_text(" ".join(words[1:]), st, depth + 1)
        return
    if b == "find":
        j = 1
        while j < len(words) and (words[j] in ("-L", "-P", "-H") or re.fullmatch(r"-O\d*", words[j])
                                  or words[j] == "-D"):
            j += 2 if words[j] == "-D" else 1
        targets = []
        while j < len(words) and not words[j].startswith("-") and words[j] not in ("(", "!", "__LP__"):
            targets.append(words[j]); j += 1
        NOFILTER = ("-depth", "-xdev", "-mount", "-ignore_readdir_race", "-print", "-print0", "-true",
                    "-ls", "-a", "-and")

        def filters(seq):
            alts, cur, d, kk = [], [], 0, 0
            while kk < len(seq):
                w = seq[kk]
                if w in ("(", "__LP__"):
                    d += 1; cur.append(w)
                elif w in (")", "__RP__"):
                    d -= 1; cur.append(w)
                elif w in ("-o", "-or", ",") and d == 0:
                    alts.append(cur); cur = []
                elif w in ("-mindepth", "-maxdepth") and d == 0:
                    kk += 1
                else:
                    cur.append(w)
                kk += 1
            alts.append(cur)

            def alt_filters(a):
                if not a:
                    return False
                if a[0] in ("(", "__LP__") and a[-1] in (")", "__RP__"):
                    return filters(a[1:-1])
                return any(w not in NOFILTER and w not in ("(", ")", "__LP__", "__RP__") for w in a)
            return all(alt_filters(a) for a in alts)
        # session 8 (rule 2): a root, or a -name/-path pattern, that names this repository's
        # .git makes -delete and -exec judged against it, whatever the other predicates
        cand = None
        for w in targets or ["."]:
            t = resolve_vars(str(w), st)
            if STDIN_MARK in t:
                if _G["loop"] and _stdin_target(t, st) and \
                        ("-delete" in words or any(x in words for x in ("-exec", "-execdir"))):
                    raise Unjudged("find's starting point comes from stdin (xargs); the guard cannot judge it")
                continue
            if names_git(t):
                cand = t
                break
        if cand is None:
            for k2 in range(j, len(words) - 1):
                if words[k2] in ("-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex",
                                 "-iregex") and names_git(resolve_vars(str(words[k2 + 1]), st)) and \
                        not (k2 > 0 and words[k2 - 1] in ("!", "-not")):
                    root = resolve_vars(str((targets or ["."])[0]), st).rstrip("/") or "."
                    cand = root + "/.git"
                    break
        if cand is not None:
            if "-delete" in words:
                hit = rm_destroys_repo(["rm", "-r", cand], st)
                if hit:
                    raise Deny("destructive", "find " + " ".join(str(t) for t in targets or ["."]) + " -delete"
                               + hit[hit.index(" (", 5):])
                if _G["loop"] and writes_git_dir(cand, st):
                    raise Deny("loop", "find … -delete (%s)" % cand)
            for k2, w in enumerate(words):
                if w in ("-exec", "-execdir", "-ok", "-okdir"):
                    tail = [W(str(x).replace("{}", cand), getattr(x, "lit", True)) if "{}" in str(x) else x
                            for x in words[k2 + 1:]]
                    while tail and tail[-1] in (";", "+", "\\;"):
                        tail = tail[:-1]
                    check_words(tail, [], st.inherit(envx), depth + 1)
                    break
        if _G["loop"] and cwd_in_git(st) and ("-delete" in words or any(x in words for x in ("-exec", "-execdir"))):
            for w in targets or ["."]:
                t = expand(resolve_vars(str(w), st), st.cwd)
                if t is not None and writes_git_dir(t, st) and "-delete" in words:
                    raise Deny("loop", "find %s -delete (inside .git)" % w)
        kk = j
        while kk < len(words) and words[kk] != "-delete":
            kk += 1
        preds = ["filtered"] if filters(words[j:kk]) else []
        if "-delete" in words and not preds:
            for w in targets or ["."]:
                hit = rm_destroys_repo(["rm", "-r", w], st)
                if hit:
                    raise Deny("destructive", "find " + w + " -delete" + hit[hit.index(" (", 5):])
        for j, w in enumerate(words):
            if w in ("-exec", "-execdir", "-ok", "-okdir"):
                tail = list(words[j + 1:])
                while tail and str(tail[-1]) in (";", "+", "\\;"):
                    tail = tail[:-1]        # session 9: the terminator is find's, not an operand
                if cwd_in_git(st):
                    tail = [W(str(x).replace("{}", "./" + STDIN_MARK)) if "{}" in str(x) else x for x in tail]
                check_words(tail, [], st.inherit(envx), depth + 1)
                return
        return
    if _G["loop"] and b not in SAFE_HEADS and depth < MAX_DEPTH:
        _structural(b, words, st, depth)


STDIN_SHELLS = SHELLS | {"at", "batch", "newgrp"}     # session 8: they read a script from stdin

# Session 8 (rule 1): programs whose arguments are DATA — they may name git or
# rm in their argv, they never run it as a command. Any other head that is not
# a known wrapper is judged structurally (_structural).
SAFE_HEADS = {
    "echo", "printf", "cat", "grep", "rg", "egrep", "fgrep", "awk", "gawk", "mawk", "sed", "sort", "uniq", "head",
    "tail", "wc", "cut", "tr", "tee", "less", "more", "diff", "cmp", "file", "stat", "ls", "test", "[", "[[",
    "true", "false", ":", "type", "which", "whereis", "man", "help", "python", "python3", "node", "npm", "npx",
    "pnpm", "yarn", "cargo", "go", "make", "pytest", "ruff", "mypy", "black", "jq", "yq", "gh", "pip", "pip3",
    "uv", "poetry", "tsc", "eslint", "prettier", "deno", "bun", "java", "javac", "mvn", "gradle", "rustc", "gcc",
    "g++", "cc", "clang", "ld", "mkdir", "touch", "basename", "dirname", "realpath", "readlink", "date", "sleep",
    "seq", "env", "export", "unset", "local", "declare", "set", "shift", "return", "exit", "read", "cd", "pwd",
    "pushd", "popd", "printenv", "id", "whoami", "hostname", "uname", "du", "df", "tree", "column", "nl",
    "xxd", "od", "hexdump", "base64", "sha256sum", "md5sum", "sha1sum", "shellcheck", "shfmt", "bats", "jest",
    "vitest", "playwright", "tox", "nox", "pre-commit", "ruby", "perl", "php", "lua", "Rscript", "julia",
    "wait", "kill", "pgrep", "ps", "top", "free", "lsof", "nproc", "getconf", "locale", "iconv", "fold", "fmt",
    "paste", "join", "comm", "expand", "unexpand", "rev", "tac", "shuf", "yes", "dd", "cp", "mv", "ln", "rm",
    "rmdir", "chmod", "chown", "chgrp", "install", "rsync", "truncate", "unlink", "gzip", "gunzip", "xz", "unxz",
    "bzip2", "bunzip2", "zstd", "unzstd", "patch", "tar", "gtar", "bsdtar", "unzip", "zip", "cpio", "7z", "7za",
    "7zr", "curl", "wget", "split", "csplit", "ar", "chattr", "setfacl", "setcap", "alias", "source", ".", "let",
    "trap", "eval", "exec", "command", "builtin", "xargs", "find", "git",
} | SHELLS


def _script_file_arg(words, st, envx, depth):
    """Session 9 (F9): a shell or `source`/`.` whose SCRIPT is a process
    substitution (`bash <(…)`, `source <(…)`) or an fd an `exec N<<<` filled:
    a literal echo/printf body is judged as the script; anything else cannot be."""
    b = os.path.basename(str(words[0]))
    if b in SHELLS:
        j = 1
        while j < len(words) and str(words[j])[:1] in ("-", "+") and str(words[j]) != "-":
            if "c" in str(words[j])[1:] and not str(words[j]).startswith("--"):
                return
            j += 2 if str(words[j]) in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file") else 1
        script = words[j] if j < len(words) else None
    elif b in (".", "source"):
        script = words[1] if len(words) > 1 else None
    else:
        return
    if script is None:
        return
    sc = str(script)
    if sc.startswith("<(") and sc.endswith(")"):
        inner = sc[2:-1].strip()
        if re.match(r"^(cat|curl|wget)\s", inner) and "|" not in inner and ";" not in inner:
            return      # a script FILE (or download) by another spelling: G6's scope, allowed with record
        text = _literal_output(inner, st)
        if text is None:
            raise Unjudged("a shell runs a script from a process substitution the guard cannot read")
        check_text(text, st.inherit(envx), depth + 1)
    m = re.fullmatch(r"/dev/fd/(\d+)|/proc/self/fd/(\d+)", sc)
    if m:
        fd = m.group(1) or m.group(2)
        if "__fd_" + fd in st.vars:
            v = st.vars["__fd_" + fd]
            if v is None:
                raise Unjudged("a shell runs a script from fd %s, which the guard cannot read" % fd)
            check_text(v, st.inherit(envx), depth + 1)


def _resolved_words(words, st):
    """The words with every expansion the walk can name substituted; None when
    one cannot be (session 10)."""
    out = []
    for w in words:
        if getattr(w, "lit", True):
            out.append(w)
            continue
        r = resolve_vars(str(w), st)
        if "$" in r or "`" in r or STDIN_MARK in r:
            return None
        out.append(W(r))
    return out


def _inner_calls(node, data):
    """Session 10 (F1): every simple command's words inside a compound
    command (not inside substitutions), in order."""
    out = []

    def walk(n):
        if isinstance(n, dict):
            t = n.get("Type")
            if t in ("CmdSubst", "ProcSubst"):
                return
            if t == "CallExpr" and n.get("Args"):
                out.append([word(a, data) for a in n["Args"]])
                return
            for v in n.values():
                if isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
    walk(node)
    return out[:64]


def _literal_output(text, st):
    """What a command line PRINTS when every command in it is a literal echo /
    printf (session 9, F9/F10); None otherwise."""
    try:
        tree, data = parse(text)
    except Unjudged:
        return None
    outs = []

    def walk(stmts):
        for s_ in stmts:
            c = s_.get("Cmd") or {}
            t = c.get("Type")
            if t == "CallExpr" and c.get("Args") and not c.get("Assigns"):
                ws = [word(a, data) for a in c["Args"]]
                if str(ws[0]) in ("true", ":") and len(ws) == 1:
                    continue        # session 10: prints nothing
                if os.path.basename(str(ws[0])) not in ("echo", "printf") or not all(w.lit for w in ws):
                    return False
                txt = echoed_text(ws)
                outs.append(txt if txt.endswith("\n") or os.path.basename(str(ws[0])) == "printf" else txt + "\n")
            elif t in ("Block", "Subshell"):
                if not walk(c.get("Stmts") or []):
                    return False
            else:
                return False
        return True
    return "".join(outs) if walk(tree.get("Stmts") or []) else None


def _syntax_check_only(words):
    """`bash -n …` / `sh -n` / `bash -c -n …` / `bash -nc …`: with -n among
    the leading options the shell parses and runs nothing (session 9)."""
    for w in words[1:]:
        if not w.startswith("-") or w.startswith("--"):
            break
        if "n" in w[1:]:
            return True
    return False


def _replaces_git(b, words, st):
    """Session 9 (F8): a copy/move/sync whose destination is this repository's
    root and whose source is a `.git` — or a directory's CONTENTS (`dir/.`,
    `dir/.*`, `dir/` for rsync, `-T`) — replaces this repository's .git."""
    args = list(words[1:])
    tdirs = _t_dirs(args)
    pos = _file_args(args, ("-S", "--suffix", "-t", "--target-directory", "-e", "--rsh", "--exclude",
                            "--include", "--filter", "-f", "-m", "--mode", "-o", "--owner", "-g", "--group"))
    if tdirs:
        dest, srcs = tdirs[-1], pos
    elif len(pos) >= 2:
        dest, srcs = pos[-1], pos[:-1]
    else:
        return
    if not is_repo_root(dest, st):
        return
    contents = "-T" in args or "--no-target-directory" in args or \
        any(str(a).startswith("-") and not str(a).startswith("--") and "T" in str(a)[1:] for a in args)
    for src in srcs:
        r = resolve_vars(str(src), st).rstrip("/") if b != "rsync" else resolve_vars(str(src), st)
        base = os.path.basename(r.rstrip("/"))
        if base == ".git" or contents or r.endswith(("/.", "/.*")) or base in (".", ".*") or \
                (b == "rsync" and str(src).endswith("/")):
            raise Deny("loop", "%s %s → the repository root (replaces this repository's .git)" % (b, src))


def _stdin_target(t, st):
    """Session 8 (rule 2): a target xargs fills from stdin with no literal
    path of its own (`{}`, `./{}`, an appended item) — or any stdin-filled
    target when the stdin names .git, or the cwd is inside .git (session 9)."""
    t = str(t)
    if STDIN_MARK not in t:
        return False
    if st.stdin_git or cwd_in_git(st):
        return True
    if st.pipe_literal is not None:
        return False        # session 10: a literal pipe — xargs_items judges each concrete item
    head, tail = t.split(STDIN_MARK, 1)
    if names_git(tail):
        return True         # `{}/.git`
    return head in ("", "./") and tail in ("", "/")     # `{}/node_modules` names its own leaf


def _recursive_rm(words):
    return any((w.startswith("-") and not w.startswith("--") and "r" in w[1:].lower()) or w == "--recursive"
               for w in words[1:])


def _split_expanded(t, st):
    """A target after resolution, split as bash splits an unquoted expansion
    (`"${a[@]}"` / `$@` give one word per element too) — session 8."""
    if "$" not in str(t):
        return [t]
    r = resolve_vars(str(t), st)
    return r.split() or [r]


def _structural(b, words, st, depth):
    """Session 8 (rule 1): an unrecognised program (not a known wrapper, not a
    data program) whose argv carries a reserved command — `git <write>`, a
    recursive `rm` of this repository or its .git, a .git writer aimed at .git,
    or a string argument that IS such a command line — runs it: refused, the
    real command named."""
    def judged(ws, text=None):
        try:
            if text is not None:
                check_text(text, st.child(), depth + 1)
            else:
                check_words(ws, [], st.child(), depth + 1)
        except Deny as d:
            return d
        except Exception:       # noqa: BLE001 — what the guard cannot judge here is data
            return None
        return None
    for k in range(1, len(words)):
        bk = os.path.basename(str(words[k]))
        hit = None
        if bk in ("git", "rm") or bk in GIT_DIR_WRITERS or bk in SHELLS:
            hit = judged(list(words[k:]))
        elif " " in str(words[k]) and getattr(words[k], "lit", True):
            hit = judged(None, str(words[k]))
        if hit is not None:
            raise Unjudged("an unrecognised program (%s) runs a reserved command (%s); the guard cannot judge "
                           "the wrapper" % (b, hit.what))


def _check_trap(words, st, depth):
    """NEW (C1 stage 4, review G2): `trap ACTION SIGNAL…` — the action string
    runs later in this shell (at EXIT, on a signal), so it is parsed as a body
    and every command in it judged, like `bash -c`. `trap -p`/`-l`, a reset
    (`-` or a lone signal) and an ignore ('') run nothing."""
    args = list(words[1:])
    if args[:1] == ["--"]:
        args = args[1:]
    if len(args) < 2 or args[0] in ("-", "") or args[0] in ("-p", "-l", "-P"):
        return
    if _G["loop"] and not getattr(args[0], "lit", True):
        raise Unjudged("a trap action is not a literal; the guard cannot judge what runs")
    check_text(args[0], st.child(), depth + 1)


# NEW (C1 stage 4, review G4): writes into a repository's .git by tools that
# are not git. Each entry gives the file arguments the tool WRITES (a read —
# `cat .git/HEAD`, `cp .git/HEAD /tmp/x` — is never one); `touch` is harmless.

def _file_args(args, with_arg=()):
    out, j, ended = [], 0, False
    while j < len(args):
        a = args[j]
        if not ended and a == "--":
            ended = True
        elif not ended and a.startswith("-") and a != "-":
            j += 2 if a in with_arg else 1
            continue
        else:
            out.append(a)
        j += 1
    return out


def _target_dir(args, with_arg):
    td = _t_dirs(args)
    if td:
        return td[-1:]
    for j, a in enumerate(args):
        if a in ("-t", "--target-directory") and j + 1 < len(args):
            return [args[j + 1]]
        if a.startswith("--target-directory="):
            return [a.split("=", 1)[1]]
        if a.startswith("-t") and len(a) > 2 and not a.startswith("--"):
            return [a[2:]]
    pos = _file_args(args, with_arg)
    return pos[-1:] if len(pos) >= 2 else []


def _t_dirs(args):
    """`-t DIR` / `--target-directory=DIR` / `-tDIR`: the destination (session 6, G4)."""
    out = []
    for j, a in enumerate(args):
        if a in ("-t", "--target-directory") and j + 1 < len(args):
            out.append(args[j + 1])
        elif a.startswith("--target-directory="):
            out.append(a.split("=", 1)[1])
        elif a.startswith("-t") and len(a) > 2 and not a.startswith("--"):
            out.append(a[2:])
        elif a.startswith("-") and not a.startswith("--") and a.endswith("t") and len(a) > 2 and j + 1 < len(args):
            out.append(args[j + 1])     # session 9: `-st DIR` — t last in a cluster takes the next word
    return out


def _outputs(args, names):
    out = []
    for j, a in enumerate(args):
        if a in names and j + 1 < len(args):
            out.append(args[j + 1])
        else:
            for n in names:
                if n.startswith("--") and a.startswith(n + "="):
                    out.append(a.split("=", 1)[1])
    return out


def _compress_files(args):
    """gzip/xz/bzip2/zstd replace each FILE in place; to stdout, a test or a
    listing, only an explicit -o output is written."""
    to_stdout = any(a in ("--stdout", "--to-stdout", "--test", "--list") or
                    (a.startswith("-") and not a.startswith("--") and set(a[1:]) & set("ctl"))
                    for a in args)
    outs = _outputs(args, ("-o", "--output"))
    if to_stdout:
        return outs
    return _file_args(args, ("-S", "--suffix", "-T", "-o", "--output", "-b", "-M", "-D")) + outs


def _patch_files(args):
    """patch [ORIGFILE [PATCHFILE]]: the file it patches, and -o OUT."""
    pos = _file_args(args, ("-p", "-i", "-o", "-d", "-D", "-F", "-B", "-Y", "-z", "-r", "-V", "--input",
                            "--output", "--directory", "--strip", "--fuzz", "--reject-file", "--prefix",
                            "--suffix", "--basename-prefix", "--ifdef", "--quoting-style",
                            "--version-control"))
    if any(str(a) in ("--dry-run", "-C", "--check") for a in args):
        return []       # session 9: a dry run writes nothing
    outs = _outputs(args, ("-o", "--output"))
    if outs:
        return outs     # session 9: with -o the original is not patched
    dirs = _outputs(args, ("-d", "--directory"))
    return pos[:1] or [(dirs[-1] if dirs else ".")]     # no ORIGFILE: the files the diff names, under -d / the cwd


TAR_OPT_ARG = "fCbTXgKNIL"


def _tar_files(args):
    """tar/bsdtar (session 7): in extract mode the directories it writes into
    (-C/--directory) and the member paths named on the line under them; in
    create/append/update mode the archive (-f) it writes. List/diff: nothing."""
    if not args:
        return []
    mode, archive, dirs, members, j = None, None, [], [], 0
    toks = [str(t) for t in args]

    def setmode(ch):
        nonlocal mode
        if mode is None and ch in "xcruA":
            mode = "x" if ch == "x" else "c"
        elif mode is None and ch in "td":
            mode = "t"

    def take(ch, val):
        nonlocal archive
        if ch == "f":
            archive = val
        elif ch == "C":
            dirs.append(val)
    if not toks[0].startswith("-"):          # the old style: `tar xzf F -C D`
        pend = []
        for ch in toks[0]:
            setmode(ch)
            if ch in TAR_OPT_ARG:
                pend.append(ch)
        j = 1
        for ch in pend:
            if j < len(toks):
                take(ch, toks[j])
                j += 1
    while j < len(toks):
        a = toks[j]
        if a.startswith("--"):
            n, eq, v = a.partition("=")
            if n in ("--extract", "--get"):
                setmode("x")
            elif n in ("--create", "--append", "--update", "--concatenate", "--catenate"):
                setmode("c")
            elif n in ("--list", "--diff", "--compare"):
                setmode("t")
            elif n in ("--directory", "--file"):
                if not eq and j + 1 < len(toks):
                    j += 1
                    v = toks[j]
                take("C" if n == "--directory" else "f", v)
            j += 1
            continue
        if a.startswith("-") and len(a) > 1:
            for k in range(1, len(a)):
                ch = a[k]
                setmode(ch)
                if ch in TAR_OPT_ARG:
                    v = a[k + 1:]
                    if not v and j + 1 < len(toks):
                        j += 1
                        v = toks[j]
                    take(ch, v)
                    break
            j += 1
            continue
        members.append(a)
        j += 1
    if mode == "x":
        base = dirs[-1] if dirs else ""
        return dirs + [os.path.join(base, m) if base else m for m in members]
    if mode == "c":
        return [archive] if archive and archive != "-" else []
    return []


def _tar_mode(args):
    toks = [str(t) for t in args]
    if toks and not toks[0].startswith("-"):
        for ch in toks[0]:
            if ch in "xcruAtd":
                return "x" if ch == "x" else ("t" if ch in "td" else "c")
    for t in toks:
        if t in ("--extract", "--get"):
            return "x"
        if t.startswith("-") and not t.startswith("--"):
            for ch in t[1:]:
                if ch in TAR_OPT_ARG:
                    break
                if ch in "xcruAtd":
                    return "x" if ch == "x" else ("t" if ch in "td" else "c")
    return None


def _cpio_extract(args):
    if any(str(t) in ("--list",) or (str(t).startswith("-") and not str(t).startswith("--") and "t" in str(t)[1:])
           for t in args):
        return False        # session 9: -t lists
    return any(str(t) == "--extract" or (str(t).startswith("-") and not str(t).startswith("--") and "i" in str(t)[1:])
               for t in args)


def _curl_files(args):
    """curl -o/--output FILE; -O/--remote-name writes into the cwd (or --output-dir)."""
    toks = [str(t) for t in args]
    outs = _outputs(toks, ("-o", "--output")) + [t.split("=", 1)[1] for t in toks if t.startswith("--output=")]
    outs += [t[2:] for t in toks if t.startswith("-o") and len(t) > 2 and not t.startswith("--")]
    outs = [o for o in outs if o != "-"]        # session 9: `-o -` is stdout
    if any(t in ("-O", "--remote-name", "--remote-name-all") or
           (t.startswith("-") and not t.startswith("--") and "O" in t[1:]) for t in toks):
        outs += _outputs(toks, ("--output-dir",)) or ["."]
    return outs


def _wget_files(args):
    """wget -O/--output-document FILE, -P/--directory-prefix DIR, else the cwd."""
    toks = [str(t) for t in args]
    outs = _outputs(toks, ("-O", "--output-document", "-P", "--directory-prefix"))
    outs += [t.split("=", 1)[1] for t in toks if t.startswith(("--output-document=", "--directory-prefix="))]
    for j, t in enumerate(toks):        # session 9: `-qO-` — the cluster's O/P takes the rest or the next word
        if t.startswith("-") and not t.startswith("--") and len(t) > 2:
            for k, ch in enumerate(t[1:], 1):
                if ch in "OP":
                    outs.append(t[k + 1:] if t[k + 1:] else (toks[j + 1] if j + 1 < len(toks) else ""))
                    break
    if not outs and any(not t.startswith("-") for t in toks):
        outs = ["."]
    return [o for o in outs if o != "-"]


def _perl_files(args):
    """perl -i (in place): its file operands (after -e scripts or the script file)."""
    toks = [str(t) for t in args]
    inplace = any(t.startswith("-") and not t.startswith("--") and "i" in t[1:].split("e")[0] for t in toks)
    if not inplace:
        return []
    pos, scripted, j = [], False, 0
    while j < len(toks):
        t = toks[j]
        if t.startswith("-") and not t.startswith("--"):
            if t[-1:] in ("e", "E") and j + 1 < len(toks):
                scripted = True
                j += 2
                continue
            j += 1
            continue
        pos.append(t)
        j += 1
    return pos if scripted else pos[1:]


def _cpio_files(args):
    """cpio -i (extract) -D DIR / --directory=DIR (session 7); a `D` inside a
    short cluster takes the next word."""
    toks = [str(t) for t in args]
    extract = any(t in ("--extract",) or (t.startswith("-") and not t.startswith("--") and "i" in t[1:])
                  for t in toks)
    out = []
    for j, t in enumerate(toks):
        if t.startswith("--directory="):
            out.append(t.split("=", 1)[1])
        elif t == "--directory" and j + 1 < len(toks):
            out.append(toks[j + 1])
        elif t.startswith("-") and not t.startswith("--") and "D" in t[1:]:
            rest = t[t.index("D") + 1:]
            out.append(rest if rest else (toks[j + 1] if j + 1 < len(toks) else ""))
    return out if extract else []


def _sed_in_place(a):
    if a == "--in-place" or a.startswith("--in-place="):
        return True
    if not a.startswith("-") or a.startswith("--"):
        return False
    for ch in a[1:]:
        if ch == "i":
            return True
        if ch in "efl":         # the rest of the cluster is that option's argument
            return False
    return False


def _sed_files(args):
    if not any(_sed_in_place(a) for a in args):
        return []
    scripted = any(a in ("-e", "-f", "--expression", "--file") or a.startswith(("--expression=", "--file="))
                   for a in args)
    pos = _file_args(args, ("-e", "-f", "-l", "--expression", "--file", "--line-length"))
    return pos if scripted else pos[1:]


def _mode_files(args):
    """chmod/chown/chgrp: the first operand is the mode/owner unless --reference names it."""
    pos = _file_args(args)
    return pos if any(a.startswith("--reference=") for a in args) else pos[1:]


GIT_DIR_WRITERS = {
    "tee": lambda a: _file_args(a, ("--output-error",)),
    "cp": lambda a: _target_dir(a, ("-S", "--suffix")),
    "mv": lambda a: _file_args(a, ("-S", "--suffix", "-t", "--target-directory")) + _t_dirs(a),
    "ln": lambda a: _target_dir(a, ("-S", "--suffix")) or (["."] if len(_file_args(a, ("-S", "--suffix"))) == 1
                                                           else []),
    "install": lambda a: (_file_args(a, ("-m", "--mode", "-o", "--owner", "-g", "--group", "-S", "--suffix"))
                          if "-d" in a or "--directory" in a else
                          _target_dir(a, ("-m", "--mode", "-o", "--owner", "-g", "--group", "-S", "--suffix"))),
    "rsync": lambda a: _file_args(a, ("-e", "--rsh", "--exclude", "--include", "--filter", "-f", "--files-from",
                                      "--log-file", "--password-file", "--port", "--chmod", "-T", "--temp-dir"))[-1:],
    "dd": lambda a: [x[3:] for x in a if x.startswith("of=")],
    "sed": _sed_files,
    "truncate": lambda a: _file_args(a, ("-s", "--size", "-r", "--reference")),
    "chmod": _mode_files,
    "chown": _mode_files,
    "chgrp": _mode_files,
}

GIT_DIR_WRITERS.update({    # C1 stage 4, session 6: removers and in-place replacers
    "rm": lambda a: _file_args(a),
    "unlink": lambda a: _file_args(a),
    "gzip": lambda a: _compress_files(a),
    "gunzip": lambda a: _compress_files(a),
    "xz": lambda a: _compress_files(a),
    "unxz": lambda a: _compress_files(a),
    "bzip2": lambda a: _compress_files(a),
    "bunzip2": lambda a: _compress_files(a),
    "zstd": lambda a: _compress_files(a),
    "unzstd": lambda a: _compress_files(a),
    "patch": lambda a: _patch_files(a),
})

GIT_DIR_WRITERS.update({    # C1 stage 4, session 7: archive extractors and archive writers
    "tar": lambda a: _tar_files(a),
    "gtar": lambda a: _tar_files(a),
    "bsdtar": lambda a: _tar_files(a),
    "unzip": lambda a: _outputs(a, ("-d",)) + [x[2:] for x in a if x.startswith("-d") and len(x) > 2],
    "cpio": lambda a: _cpio_files(a),
    "7z": lambda a: [x[2:] for x in a if x.startswith("-o") and len(x) > 2],
    "7za": lambda a: [x[2:] for x in a if x.startswith("-o") and len(x) > 2],
    "7zr": lambda a: [x[2:] for x in a if x.startswith("-o") and len(x) > 2],
    "zip": lambda a: _file_args(a, ("-b", "-n", "-t", "-tt", "-x", "-i", "-O", "--out"))[:1] + _outputs(a, ("-O", "--out")),
})

GIT_DIR_WRITERS.update({    # C1 stage 4, session 8 (rule 4): output-position writers
    "sort": lambda a: _outputs(a, ("-o", "--output")) + [x.split("=", 1)[1] for x in a if str(x).startswith("--output=")]
    + [x[2:] for x in a if str(x).startswith("-o") and len(x) > 2],
    "shuf": lambda a: _outputs(a, ("-o", "--output")) + [x.split("=", 1)[1] for x in a if str(x).startswith("--output=")],
    "uniq": lambda a: _file_args(a, ("-f", "-s", "-w", "--skip-fields", "--skip-chars", "--check-chars"))[1:2],
    "split": lambda a: (_file_args(a, ("-l", "-b", "-C", "-n", "-a", "-t", "--additional-suffix", "--filter",
                                       "--lines", "--bytes", "--line-bytes", "--number", "--suffix-length"))[1:2]
                        or ["x"]),      # session 9: the default prefix `x`, in the cwd
    "csplit": lambda a: _outputs(a, ("-f", "--prefix")) + [str(x)[2:] for x in a if str(x).startswith("-f")
                                                             and len(str(x)) > 2]
    + [str(x).split("=", 1)[1] for x in a if str(x).startswith("--prefix=")],
    "curl": lambda a: _curl_files(a),
    "wget": lambda a: _wget_files(a),
    "ar": lambda a: _file_args(a)[1:2],
    "chattr": lambda a: [x for x in _file_args(a) if not str(x).startswith(("+", "="))],
    "setfacl": lambda a: _file_args(a, ("-m", "-x", "-M", "-X", "--modify", "--remove", "--set", "--set-file")),
    "setcap": lambda a: _file_args(a)[1:],
    "rmdir": lambda a: _file_args(a),
    # session 10 (F5): CREATING a path inside .git can wedge git (.git/index.lock, refs/heads/x.lock)
    "touch": lambda a: _file_args(a, ("-d", "-r", "-t", "--date", "--reference")),
    "mkdir": lambda a: _file_args(a, ("-m", "--mode", "--context")),
    "mkfifo": lambda a: _file_args(a, ("-m", "--mode", "--context")),
    "mknod": lambda a: _file_args(a, ("-m", "--mode", "--context"))[:1],
    "sponge": lambda a: _file_args(a),      # session 9 (F7): `sponge [-a] FILE` writes FILE
    "perl": lambda a: _perl_files(a),
})
for _x in ("tar", "gtar", "bsdtar"):     # session 8: an extractor without -C writes into the cwd
    GIT_DIR_WRITERS[_x] = (lambda a: _tar_files(a) or (["."] if _tar_mode(a) == "x" else []))
GIT_DIR_WRITERS["unzip"] = lambda a: (_outputs(a, ("-d",)) + [x[2:] for x in a if str(x).startswith("-d") and len(x) > 2]
                                      or (["."] if not any(str(x).startswith(("-l", "-t", "-p", "-Z", "-v")) for x in a)
                                          else []))
GIT_DIR_WRITERS["cpio"] = lambda a: _cpio_files(a) or (["."] if _cpio_extract(a) else [])
for _x in ("7z", "7za", "7zr"):
    GIT_DIR_WRITERS[_x] = (lambda a: [x[2:] for x in a if str(x).startswith("-o") and len(x) > 2]
                           or (["."] if a and str(a[0]) in ("x", "e") else []))

REDIRECT_WRITES = (">", ">>", ">|", "<>", "&>", "&>>")


def writes_git_dir(target, st):
    """Does writing `target` (a word, relative to the walk's cwd) write this
    repository's .git — under its git dir, or the .git itself? A path the
    guard cannot resolve (an expansion) is not judged; with the cwd unknown, a
    relative path naming a `.git` component is."""
    if not target:
        return False
    top, gits = protected()
    if not top:
        return False
    target = resolve_vars(str(target), st)     # session 7: the one resolution path
    if cwd_in_git(st) and not target.startswith(("/", "~")) and \
            ("$" in target or STDIN_MARK in target or any(ch in target for ch in "*?[")):
        return True     # session 9 (F2): with the cwd inside .git an unplaceable relative target writes it
    t = expand(target, st.cwd)
    if t is None:
        return st.cwd is None and not os.path.isabs(target) and "$" not in target and \
            ".git" in target.split("/")
    rp = os.path.realpath(t)
    dot = os.path.join(top, ".git")
    return any(_under(rp, g) for g in gits) or os.path.normpath(t) == dot or rp == os.path.realpath(dot)


def cwd_in_git(st):
    """Session 9 (F2): is the walk's cwd inside this repository's git dir
    (after a followable `cd .git`, `pushd .git/objects`)?"""
    if not st.cwd:
        return False
    top, gits = protected()
    if not top:
        return False
    rp = os.path.realpath(st.cwd)
    return any(_under(rp, g) for g in gits)


def is_repo_root(target, st):
    """Session 9 (F8): does `target` resolve to this repository's root?"""
    top, _gits = protected()
    if not top:
        return False
    t = expand(resolve_vars(str(target), st), st.cwd)
    return t is not None and os.path.realpath(t) == os.path.realpath(top)


def contains_git_dir(target, st):
    """Session 9: is `target` an ancestor of this repository's git dir (a
    recursive chmod/chown/chattr/setfacl of it reaches .git)?"""
    top, gits = protected()
    if not top:
        return False
    t = expand(resolve_vars(str(target), st), st.cwd)
    if t is None:
        return False
    rp = os.path.realpath(t)
    return any(_under(g, rp) for g in gits)


def redirect_writes_git(w, st):
    """C1 stage 4 (session 6, review G1×G4, G4): does a redirection to the
    word `w` write this repository's .git? Brace expansion first (bash: one
    word, or "ambiguous redirect" and nothing is written); a target with an
    expansion is judged by what the walk can name — the variables it tracks
    (resolve_vars), else any literal `.git` component (under whatever prefix);
    a command substitution cannot be judged and is refused."""
    if getattr(w, "brace", False):
        alts = getattr(w, "alts", None)
        if alts is not None:
            if len([a for a in alts if a != ""]) != 1:
                return False        # bash refuses the redirection: nothing is written
            w = W([a for a in alts if a != ""][0])
    text = str(w)
    if STDIN_MARK in text and st.stdin_git:
        raise Unjudged("a redirection target comes from stdin, which names .git; the guard cannot judge it")
    if getattr(w, "lit", True):
        return writes_git_dir(text, st)
    if "$(" in text or "`" in text:
        raise Unjudged("a redirection target holds a command substitution; the guard cannot judge where it writes")
    t = resolve_vars(text, st)
    if "$" not in t or expand(t, st.cwd) is not None:
        return writes_git_dir(t, st)
    return ".git" in t.split("/")


# Session 8: programs that only pass data through a pipe (they never run it).
PURE_FILTERS = {"cat", "tee", "grep", "egrep", "fgrep", "rg", "sort", "uniq", "head", "tail", "wc", "cut", "less",
                "more", "diff", "cmp", "jq", "nl", "column", "od", "hexdump", "xxd", "sha256sum", "md5sum"}


def names_git(text):
    """Does `text` name a `.git` path — a component `.git`, or a glob component
    that matches `.git` (`.g*`, `.*`)? (session 8: a pipe or herestring that
    feeds xargs its targets)."""
    for comp in str(text).replace("\\0", " ").split("/"):
        for part in comp.split():
            if part == ".git" or part.endswith("/.git") or \
                    (any(ch in part for ch in "*?[") and fnmatch.fnmatchcase(".git", part.strip("'\"")) and part != "*"):
                return True
    return ".git" in str(text).split("/")


DECODERS = {"base64", "base32", "xxd", "openssl", "uudecode", "gunzip", "zcat", "xzcat", "bzcat", "rev", "tac",
            "tr"}     # session 9: a pipe head that transforms what the guard reads
EXECUTORS = {"parallel", "at", "batch", "newgrp", "eval", "source", ".", "xargs"} | SHELLS
EXEC_WORDS = re.compile(r"\b(system|exec|execvp?|popen|subprocess|spawn|eval|Popen|check_output|execSync|"
                        r"execFileSync|spawnSync|execFile|child_process)\b|print\s*\|")
EXEC_SUBCOMMANDS = {"exec", "run"}      # `docker exec …` names a subcommand, not a script call


def _may_execute(words):
    """A pipe consumer that may RUN what it reads (session 8): a shell (not
    `-n`), parallel, at/batch, xargs feeding a shell, or a program whose
    script text calls system/exec/popen/subprocess/eval. A data program —
    sed, awk '{print}', python3 printing — does not."""
    b = os.path.basename(str(words[0]))
    if b in SHELLS:
        if _syntax_check_only(words):
            return False
        for k, w in enumerate(words[1:], 1):        # session 9: `sh -c BODY` runs BODY, stdin only if BODY reads it
            if str(w).startswith("-") and not str(w).startswith("--") and "c" in str(w)[1:]:
                body = str(words[k + 1]) if k + 1 < len(words) else ""
                return bool(re.search(r"\$\(cat|eval|/dev/stdin|\bsh\b|\bbash\b|\bsource\b|(^|[;&|]\s*)\.\s",
                                      body)) or not body
        return True
    if b in EXECUTORS:
        return True
    if b == "sed" and any(re.search(r"(^|[;\n]\s*)e(\s|$)|/[gpIiMm0-9]*e[gpIiMm0-9]*$", str(w)) for w in words[1:]):
        return True     # session 10: sed's e command / s///e flag runs a shell
    if b in ("vim", "vi", "ex", "nvim", "ed") and any("!" in str(w) for w in words[1:]):
        return True
    if b in ("make", "gmake") and "-f-" in [str(w) for w in words]:
        return True
    if b in ("make", "gmake") and "-f" in [str(w) for w in words] and \
            [str(w) for w in words][[str(w) for w in words].index("-f") + 1:][:1] == ["-"]:
        return True     # a makefile from stdin
    if b in ("perl", "ruby") and any("`" in str(w) for w in words[1:]):
        return True
    return any(EXEC_WORDS.search(str(w)) for w in words[1:] if str(w) not in EXEC_SUBCOMMANDS)


def _reserved_text(text, st):
    """Would `text`, run as a shell script here — or as one line, the way xargs
    hands it on (session 9) — be refused? (session 8)"""
    for t in (text, " ".join(text.split())):
        try:
            check_text(t, st.child(), MAX_DEPTH)
        except Deny:
            return True
        except Exception:       # noqa: BLE001 — unparsable data is data
            continue
    return False


_ESC = re.compile(r"\\(x[0-9A-Fa-f]{1,2}|u[0-9A-Fa-f]{1,4}|U[0-9A-Fa-f]{1,8}|0?[0-7]{1,3}|[abefnrtv\\])")
_ESC_SIMPLE = {"a": "\a", "b": "\b", "e": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
               "\\": "\\"}


def _decode_escapes(text):
    """printf's / echo -e's backslash escapes (session 9, F11): \\xNN, \\NNN,
    \\uNNNN, \\n …, so an encoded command is judged as what it prints."""
    def sub(m):
        e = m.group(1)
        try:
            if e[0] == "x":
                return chr(int(e[1:], 16))
            if e[0] in "uU":
                return chr(int(e[1:], 16))
            if e[0] in "01234567":
                return chr(int(e, 8) & 0xFF)
        except ValueError:
            return m.group(0)
        return _ESC_SIMPLE.get(e, m.group(0))
    return _ESC.sub(sub, text)


def echoed_text(words):
    """GUARD_PY echoed_text (989-999). Session 9 (F11): printf's format and
    %b arguments, and echo -e, decode their escapes."""
    b = os.path.basename(words[0])
    args = words[1:]
    if b == "echo":
        flags = [a for a in args if a in ("-e", "-n", "-E")]
        text = " ".join(a for a in args if a not in ("-e", "-n", "-E"))
        return _decode_escapes(text) if "-e" in flags else text.replace("\\n", "\n")
    if args[:1] == ["--"]:
        args = args[1:]
    if args[:1] == ["-v"]:
        args = args[2:]
    if not args:
        return ""
    fmt, vals = args[0], list(args[1:])
    spec = re.compile(r"%([-+ 0#]*)(\d*)(?:\.(\d+))?([sbdqcixXuoeEfgG])")

    def conv(m):
        v = vals.pop(0) if vals else ""
        kind = m.group(4)
        if kind == "b":
            v = _decode_escapes(v)
        elif kind == "c":
            v = v[:1]
        if m.group(3) is not None and kind in "sbq":
            v = v[:int(m.group(3))]
        w = int(m.group(2) or 0)
        return v.ljust(w) if "-" in m.group(1) else v.rjust(w)
    f2 = _decode_escapes(fmt).replace("%%", "\x00")
    out = spec.sub(conv, f2)
    n = 0
    while vals and spec.search(f2) and n < 64:      # session 10: the format is reused
        out += spec.sub(conv, f2)
        n += 1
    return out.replace("\x00", "%")


def piped_script(words):
    """GUARD_PY piped_script (1001-1018)."""
    env = {}
    try:
        w = unwrap(list(words), env)
    except (Deny, Unjudged):
        return False
    if w and os.path.basename(w[0]) in ("at", "batch", "newgrp"):
        return True         # session 8: they run the script on their stdin
    if not w and words and os.path.basename(str(words[0])) == "parallel":
        return True         # parallel with no command runs each stdin line
    if w and w[0] in (".", "source") and w[1:2] in (["/dev/stdin"], ["-"], ["/dev/fd/0"]):
        return True
    if not w or os.path.basename(w[0]) not in SHELLS or _syntax_check_only(w):
        return False
    rest = w[1:]
    j = 0
    while j < len(rest) and rest[j][:1] in ("-", "+") and rest[j] != "-":
        if rest[j] in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file") or \
                (not rest[j].startswith("--") and rest[j][-1:] in ("o", "O") and len(rest[j]) > 2):
            j += 2; continue        # session 8: `-euo pipefail` — the cluster's o takes the next word
        if not rest[j].startswith("--") and "c" in rest[j][1:]:
            return j + 1 >= len(rest)
        j += 1
    return j >= len(rest) or rest[j] in ("-", "/dev/stdin", "/dev/fd/0") or str(rest[j]) in ("<(cat)", "<(cat -)")


class TooDeep(Exception):
    pass


# ---------------------------------------------------------------------------
# The walk (replaces GUARD_PY check_text / segments, 1023-1062)
# ---------------------------------------------------------------------------

MAX_DEPTH = 5       # strings parsed again (bash -c, eval, an alias, a piped echo) — GUARD_PY 1024


def check_text(text, st, depth=0):
    """Parse `text` and judge every command in it. Deeper than MAX_DEPTH
    re-parses is never a silent pass (GUARD_PY 1024-1025)."""
    if depth > MAX_DEPTH:
        raise TooDeep()
    tree, data = parse(text)
    _Walk(data, depth, text).stmts(tree.get("Stmts") or [], st)


def _iter_substs(node):
    """Every $(…), `…`, <(…), >(…) under `node`, not descending into one."""
    if isinstance(node, dict):
        if node.get("Type") in ("CmdSubst", "ProcSubst"):
            yield node
            return
        for v in node.values():
            if isinstance(v, (dict, list)):
                yield from _iter_substs(v)
    elif isinstance(node, list):
        for v in node:
            yield from _iter_substs(v)


class _Walk:
    def __init__(self, data, depth, text):
        self.data, self.depth = data, depth
        self.lines = text.split("\n")

    def substs(self, node, st):
        """A substitution's commands run in a subshell of the command that
        holds it: judged with a child state (GUARD_PY 1027-1028)."""
        # C1-DEVIATION 11: judged where the walk meets them (with that point's
        # cwd, as a shell runs them), not in a pre-pass from the chain's start;
        # with several violations the first in source order names the refusal.
        for s in _iter_substs(node):
            self.stmts(s.get("Stmts") or [], st.child())

    def stmts(self, stmts, st):
        for s in stmts:
            self.stmt(s, st)

    def stmt(self, s, st):
        if s.get("Background") or (s.get("Cmd") or {}).get("Type") == "CoprocClause":
            saved = st.save()
            self.cmd(s, st)
            st.restore(saved)       # `&`: its cd never reaches the next command
        else:
            self.cmd(s, st)

    def cmd(self, s, st, pipe_src=None):
        c = s.get("Cmd")
        redirs = s.get("Redirs") or []
        self.substs(redirs, st)
        if _G["loop"]:      # NEW (C1 stage 4, G4): a redirection that writes this repository's .git
            for r in redirs:
                op, wn = r.get("Op"), r.get("Word")
                if not wn:
                    continue
                w = word(wn, self.data)
                if op == ">&" and (str(w) == "-" or (w.lit and str(w).isdigit())):
                    continue        # an fd duplication or a close, not a file (session 6)
                if op in REDIRECT_WRITES or op == ">&":     # `>& word` is `&> word` (bash)
                    if redirect_writes_git(w, st):
                        raise Deny("loop", "%s %s" % (op, _src(wn, self.data)))
        if c is None:
            self.heredocs(s, redirs, st)
            return
        t = c.get("Type")
        if t == "CallExpr":
            self.substs(c.get("Assigns") or [], st)
            self.substs(c.get("Args") or [], st)
            words = [assign_word(a, self.data) for a in c.get("Assigns") or []] + \
                    expand_braces([word(a, self.data) for a in c.get("Args") or []])
            here = [word(r.get("Word"), self.data) for r in redirs if r.get("Op") == "<<<"]
            prev_stdin = st.stdin_git
            if any(names_git(resolve_vars(str(h), st)) for h in here) or \
                    any(r.get("Op") == "<" and names_git(str(word(r.get("Word"), self.data))) for r in redirs):
                st.stdin_git = True
            if not c.get("Args"):
                self.assigns(c.get("Assigns") or [], st)
            else:
                self.binds([word(a, self.data, braces=False) for a in c.get("Args") or []], here, st)
            if pipe_src and words and piped_script(words):
                check_text(echoed_text(pipe_src), st.child(), self.depth + 1)
            if words and str(words[0]) == "exec" and len(words) == 1:     # session 9 (F9): `exec 3<<< 'script'`
                for r in redirs:
                    n = (r.get("N") or {}).get("Value")
                    if n and n.isdigit() and r.get("Op") in ("<<<", "<", "<<", "<<-", "<>"):
                        w = word(r.get("Word"), self.data) if r.get("Op") == "<<<" else None
                        st.vars["__fd_" + n] = str(w) if (w is not None and w.lit) else None
            if _G["loop"] and words:
                self.shell_sink(words, redirs, st, pipe_src)
            if words:
                try:
                    check_words(words, here, st, self.depth)
                finally:
                    st.stdin_git = prev_stdin
        elif t == "BinaryCmd":
            if c.get("Op") in ("|", "|&"):
                self.pipeline(c, st)
            else:
                self.stmt(c["X"], st)
                self.stmt(c["Y"], st)
        elif t == "Subshell":
            # C1-DEVIATION 12: a subshell (like a pipeline member and `&`)
            # restores cwd, OLDPWD and the pushd stack; the bash restored the cwd.
            saved = st.save()
            self.stmts(c.get("Stmts") or [], st)
            st.restore(saved)
        elif t == "Block":
            self.stmts(c.get("Stmts") or [], st)
        elif t == "IfClause":
            node = c
            while node:
                self.stmts(node.get("Cond") or [], st)
                self.stmts(node.get("Then") or [], st)
                node = node.get("Else")
        elif t == "WhileClause":
            here = [word(r.get("Word"), self.data) for r in redirs if r.get("Op") == "<<<"]
            cond = c.get("Cond") or []
            cw = [word(a, self.data, braces=False) for a in (cond[0].get("Cmd") or {}).get("Args") or []] \
                if len(cond) == 1 and (cond[0].get("Cmd") or {}).get("Type") == "CallExpr" else []
            if here and cw:
                # session 8: `while read D; do …; done <<< W` — the loop's herestring feeds the read
                self.binds(cw, here, st)
                self.stmts(c.get("Do") or [], st)
            elif cw and os.path.basename(str(cw[0])) == "read":
                # session 10 (F4): the lines a pipe (or `< <(…)`, `< FILE`) feeds the read
                src = None
                for r in redirs:
                    if r.get("Op") == "<" and r.get("Word"):
                        t_ = _src(r["Word"], self.data)
                        src = _literal_output(t_[2:-1], st) if t_.startswith("<(") and t_.endswith(")") else None
                        src = src if src is not None else STDIN_MARK
                if src is None and st.in_pipe:
                    src = st.pipe_literal if st.pipe_literal is not None else STDIN_MARK
                if src is not None:
                    lines = [ln for ln in src.split("\n") if ln.strip()] if src != STDIN_MARK else [STDIN_MARK]
                    for ln in lines[:16]:
                        sub_st = st.child()
                        self.binds(cw, [W(ln)], sub_st)
                        self.stmts(c.get("Do") or [], sub_st)
            self.stmts(cond, st)
            self.stmts(c.get("Do") or [], st)
        elif t == "ForClause":
            self.substs(c.get("Loop"), st)
            name = ((c.get("Loop") or {}).get("Name") or {}).get("Value")
            items = (c.get("Loop") or {}).get("Items")
            loop_ = c.get("Loop") or {}
            if name and loop_.get("Type") == "WordIter" and not items and not loop_.get("InPos"):
                # session 10: `for d; do` iterates the positionals
                keys = sorted(int(k) for k in st.vars if k.isdigit() and k != "0")
                vals_ = [st.vars[str(k)] for k in keys]
                items_vals = [v for v in vals_ if v is not None]
            else:
                items_vals = []
                for v in expand_braces([word(w, self.data) for w in items or []]):
                    t = str(v)
                    if "$(" in t or "`" in t:       # session 10: `for d in $(echo .git)`
                        t = _subst_literal(t, st)
                        if t is None:
                            continue
                        items_vals.extend(t.split())
                        continue
                    t = resolve_vars(t, st)
                    if "$" in t:
                        continue
                    if any(ch in t for ch in "*?["):        # session 10: a glob item, as it matches on disk
                        import glob as _g
                        base_ = st.cwd or "/"
                        ms = _g.glob(t if os.path.isabs(t) else os.path.join(base_, t))
                        items_vals.extend(os.path.relpath(x, base_) if not os.path.isabs(t) else x
                                          for x in sorted(ms)[:16])
                        continue
                    items_vals.append(t)
            if name and items_vals:     # session 8: the body once per literal item (the first 16)
                for t in items_vals[:16]:
                    sub_st = st.child()
                    sub_st.vars[name] = t
                    self.stmts(c.get("Do") or [], sub_st)
            if name:
                st.vars[name] = None        # session 7: the loop variable is not the value it had before
            self.stmts(c.get("Do") or [], st)
        elif t == "CaseClause":
            self.substs(c.get("Word"), st)
            for item in c.get("Items") or []:
                self.substs(item.get("Patterns"), st)
                self.stmts(item.get("Stmts") or [], st)
        elif t == "FuncDecl":
            name = (c.get("Name") or {}).get("Value")
            if name:
                st.funcs[name] = (c["Body"], self.data, "\n".join(self.lines))
            # session 10 (F3): a definition runs nothing — the body is judged at each call, with
            # the call's arguments; a call deeper than the walk follows is judged with them unknown
        elif t in ("TimeClause", "CoprocClause"):
            if c.get("Stmt"):
                self.stmt(c["Stmt"], st)
        elif t == "DeclClause":     # session 7: export/declare/local/readonly/typeset set names
            self.substs(c, st)
            variant = (c.get("Variant") or {}).get("Value", "")
            flags = "".join(str(word(a["Value"], self.data, braces=False))[1:] for a in c.get("Args") or []
                            if a.get("Naked") and a.get("Value") is not None
                            and str(word(a["Value"], self.data, braces=False)).startswith("-"))
            if variant in ("local", "declare", "typeset") and st.local_frames and "g" not in flags:
                frame = st.local_frames[-1]         # session 10: function-scoped, restored at return
                for a in c.get("Args") or []:
                    n_ = (a.get("Name") or {}).get("Value")
                    if n_ and n_ not in frame:
                        frame[n_] = (n_ in st.vars, st.vars.get(n_))
            self.assigns(c.get("Args") or [], st, export=variant == "export" or "x" in flags,
                         nameref="n" in flags)
        else:   # TestClause, ArithmCmd, LetClause, TestDecl: only what they expand runs
            self.substs(c, st)
        self.heredocs(s, redirs, st)

    def xargs_items(self, words, text, st):
        """Session 9: xargs fed a LITERAL pipe — each item it will pass (a line
        with -I/-i/-L, else each word) is put into the command and judged as
        the command that runs (`echo git | xargs -I{} rm -rf .{}`)."""
        env = {}
        try:
            cmd = unwrap(list(words), env)
        except (Deny, Unjudged):
            return
        if not cmd:
            return
        items = [x for x in text.split("\n") if x.strip()] if env.get("__XARGS_REPL__") or \
            any(str(w) in ("-L", "-l") or str(w).startswith(("-L", "-l")) for w in words) else text.split()
        if not env.get("__XARGS_REPL__"):
            items = [" ".join(items)] if items else []
        for it in items[:16]:
            concrete = []
            for w in cmd:
                if STDIN_MARK in str(w):
                    if env.get("__XARGS_REPL__"):
                        concrete.append(W(str(w).replace(STDIN_MARK, it)))
                    else:
                        concrete.extend(W(x) for x in it.split())
                else:
                    concrete.append(w)
            check_words(concrete, [], st.child(), self.depth + 1)

    def shell_sink(self, words, redirs, st, pipe_src):
        """Session 9 (F9): output sent INTO a shell through a process
        substitution — `> >(bash)`, `tee >(sh)` — is a script: a literal
        echo/printf (or the literal the pipe feeds tee/cat) is judged; anything
        else cannot be."""
        def to_shell(text):
            t = str(text)
            if not (t.startswith(">(") and t.endswith(")")):
                return False
            try:
                tree, data = parse(t[2:-1])
                c = (tree.get("Stmts") or [{}])[0].get("Cmd") or {}
                ws = [word(a, data) for a in c.get("Args") or []]
            except Exception:       # noqa: BLE001
                return True
            return bool(ws) and piped_script(ws)
        b = os.path.basename(str(words[0]))
        sink = any(r.get("Op") in (">", ">>", ">|", "&>") and r.get("Word") and
                   to_shell(_src(r["Word"], self.data)) for r in redirs) or \
            (b == "tee" and any(to_shell(w) for w in words[1:]))
        if not sink:
            return
        if b in ("echo", "printf") and all(w.lit for w in words):
            text = echoed_text(words)
        elif b in ("tee", "cat") and pipe_src:
            text = echoed_text(pipe_src)
        else:
            raise Unjudged("output goes into a shell through a process substitution; the guard cannot read it")
        check_text(text, st.child(), self.depth + 1)

    def assigns(self, assigns, st, export=False, nameref=False):
        """`NAME=value` that persists in the shell (no command; or a
        declaration — export/declare/local/readonly/typeset): the walk keeps
        the value when it can name it (session 6), else marks the name unknown.
        Session 7: `+=` appends to a known value, an array `a=(…)` keeps each
        literal element as `a[N]` (and `a` as `a[0]`); an exported
        GIT_CONFIG_* name is remembered (check_git)."""
        for a in assigns:
            name = (a.get("Name") or {}).get("Value", "")
            if not name and a.get("Naked") and a.get("Value") is not None:
                # session 8: `declare $X=v` — a name the walk can resolve
                t = resolve_vars(str(word(a["Value"], self.data, braces=False)), st)
                m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", t, re.S)
                if m and not t.startswith("-"):
                    st.vars[m.group(1)] = None if "$" in m.group(2) else m.group(2)
                    if export:
                        st.exported[m.group(1)] = st.vars[m.group(1)]
                continue
            if not name:
                continue            # a declaration's option word (-r, -x)
            if export and (name in GIT_CONFIG_ENV or name.startswith(GIT_CONFIG_ENV_PREFIXES)):
                st.git_config_env = True
            if nameref:             # session 8: `declare -n R=D`
                v = word(a.get("Value"), self.data, braces=False) if a.get("Value") is not None else W("")
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(v)):
                    st.namerefs[name] = str(v)
                continue
            name = st.namerefs.get(name, name)
            if a.get("Index") is not None:
                iw = word(a["Index"], self.data, braces=False) if a["Index"].get("Parts") else W("")
                v = word(a.get("Value"), self.data, braces=False) if a.get("Value") is not None else W("")
                t = resolve_vars(str(v), st)
                ok = str(iw).isdigit() and "$" not in t
                st.vars["%s[%s]" % (name, iw if ok else "?")] = t if ok else None
                if ok and str(iw) == "0":
                    st.vars[name] = t
                elif not ok:
                    st.vars[name] = st.vars.get(name) if name in st.vars else None
                continue
            if a.get("Array") is not None:
                for k in [k for k in st.vars if k.startswith(name + "[")]:
                    del st.vars[k]
                elems = (a["Array"].get("Elems") or [])
                vals = []
                for e in elems:
                    v = word(e.get("Value"), self.data, braces=False) if e.get("Value") is not None else W("")
                    t = resolve_vars(str(v), st)
                    vals.append(None if (e.get("Index") is not None or "$" in t or "`" in t) else t)
                for i, v in enumerate(vals):
                    st.vars["%s[%d]" % (name, i)] = v
                st.vars[name] = vals[0] if vals else ""
                continue
            if a.get("Naked") and a.get("Value") is None:
                continue            # `export X`: the value is unchanged
            v = word(a.get("Value"), self.data, braces=False) if a.get("Value") is not None else W("")
            t = resolve_vars(str(v), st)
            t = None if ("$" in t or "`" in t or "$(" in str(v)) else t
            if a.get("Append"):
                prev = st.vars.get(name, UNKNOWN_VAR) if name in st.vars else None
                t = None if (t is None or prev is None or prev == UNKNOWN_VAR) else prev + t
            st.vars[name] = t
            if export:
                st.exported[name] = t
            for k in [k for k in st.vars if k.startswith(name + "[")]:
                del st.vars[k]

    def binds(self, words, here, st):
        """Builtins that set a variable (session 7): `read [opts] NAME… [<<< W]`
        (one name and a literal herestring: its value, whitespace-trimmed;
        otherwise unknown), `printf -v NAME FMT ARGS…` (the formatted literal),
        `mapfile`/`readarray`/`getopts` (unknown)."""
        if not words:
            return
        b = os.path.basename(words[0])
        if b == "read":
            names, j = [], 1
            while j < len(words):
                w = words[j]
                if w.startswith("-") and w != "-":
                    j += 2 if w in ("-a", "-d", "-i", "-n", "-N", "-p", "-t", "-u") else 1
                    continue
                names.append(str(w))
                j += 1
            names = names or ["REPLY"]
            if not here:        # session 10: read from the pipe the walk knows, else from stdin it does not
                lit_ = st.pipe_literal if st.in_pipe else None
                here = [W(lit_.split("\n")[0])] if lit_ is not None else [W(STDIN_MARK)]
            if here and str(here[0]) == STDIN_MARK:
                for n in names:
                    st.vars[n] = STDIN_MARK      # session 10: the line comes from stdin
            elif len(names) == 1 and len(here) == 1 and "-a" not in words and \
                    (getattr(here[0], "lit", True) or "$" not in resolve_vars(str(here[0]), st)):
                st.vars[names[0]] = resolve_vars(str(here[0]), st).strip(" \t\n")
            else:
                for n in names:
                    st.vars[n] = None
        elif b == "printf" and len(words) >= 4 and words[1] == "-v":
            rw_ = _resolved_words(words[3:], st)
            if rw_ is not None:
                st.vars[str(words[2])] = echoed_text([W("printf")] + list(rw_))
            else:
                st.vars[str(words[2])] = None
        elif b in ("mapfile", "readarray") and [w for w in words[1:] if not str(w).startswith("-")]:
            name_ = [str(w) for w in words[1:] if not str(w).startswith("-")][-1]
            lines_ = [ln for ln in str(here[0]).split("\n")] if here and getattr(here[0], "lit", True) else None
            for k_ in [k_ for k_ in st.vars if k_.startswith(name_ + "[")]:
                del st.vars[k_]
            if lines_ is None:
                st.vars[name_ + "[0]"] = STDIN_MARK      # session 10: lines the walk cannot read
                st.vars[name_] = STDIN_MARK
            else:
                for i_, ln in enumerate(lines_[:64]):
                    st.vars["%s[%d]" % (name_, i_)] = ln
                st.vars[name_] = lines_[0] if lines_ else ""
        elif b in ("mapfile", "readarray", "getopts"):
            for w in words[1:]:
                if not w.startswith("-") and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(w)):
                    st.vars[str(w)] = None
        elif b == "unset" and "-f" in [str(w) for w in words[1:]]:
            for w in words[1:]:         # session 10: the function is gone
                st.funcs.pop(str(w), None)
        elif b == "shift":      # session 10: shift [N] moves the positionals the walk bound
            n_ = int(str(words[1])) if len(words) > 1 and str(words[1]).isdigit() else 1
            keys = sorted(int(k) for k in st.vars if k.isdigit() and k != "0")
            vals_ = [st.vars[str(k)] for k in keys][n_:]
            for k in keys:
                del st.vars[str(k)]
            for i_, v_ in enumerate(vals_, 1):
                st.vars[str(i_)] = v_
        elif b == "set" and len(words) > 1 and not str(words[1]).startswith(("-", "+")):
            for k in [k for k in st.vars if k.isdigit() and k != "0"]:
                del st.vars[k]
            for i_, w in enumerate(words[1:], 1):       # session 10: `set a b` sets the positionals too
                t = resolve_vars(str(w), st)
                st.vars[str(i_)] = None if "$" in t else t
        elif b == "set" and "--" in words[1:]:      # session 8: the positionals
            for k in [k for k in st.vars if k.isdigit() and k != "0"]:
                del st.vars[k]
            for i, w in enumerate(words[words.index("--") + 1:], 1):
                t = resolve_vars(str(w), st)
                st.vars[str(i)] = None if "$" in t else t
        elif b == "alias":                          # session 8: shell aliases (judged where used)
            for w in words[1:]:
                n, eq, v = str(w).partition("=")
                if eq and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", n):
                    st.sh_aliases[n] = v
        for w in words[1:]:                         # session 8: `${X:=d}` assigns an unset X
            for m in re.finditer(r"\$\{([A-Za-z_][A-Za-z0-9_]*):?=([^}$`]*)\}", str(w)):
                if m.group(1) not in st.vars and m.group(1) not in _G["env"]:
                    st.vars[m.group(1)] = m.group(2)

    def pipeline(self, c, st):
        """Every member of a pipeline runs in a subshell: its cd never reaches
        the next command; an echo/printf at the head, passed on through
        tee/cat, is what a shell member reads (GUARD_PY 1030-1060)."""
        members = []

        def flat(node):
            cmd = node.get("Cmd") or {}
            if cmd.get("Type") == "BinaryCmd" and cmd.get("Op") in ("|", "|&") and not node.get("Redirs") \
                    and not node.get("Background") and not node.get("Negated"):
                flat(cmd["X"])
                flat(cmd["Y"])
            else:
                members.append(node)
        flat(c["X"])
        flat(c["Y"])
        pipe_src = None
        upstream_git = False        # session 8: an earlier member names .git (its words)
        literal_src = None          # session 8: the head's echo/printf text, and whether a filter changed it
        transformed = False
        generated = False           # a member that generates text the guard cannot read (not curl/wget: G6)
        for i, m in enumerate(members):
            mc = m.get("Cmd") or {}
            words = [word(a, self.data) for a in mc.get("Args") or []] if mc.get("Type") == "CallExpr" else []
            b = os.path.basename(words[0]) if words else ""
            if _G["loop"] and i and (mc.get("Type") not in ("CallExpr", None) or b in st.funcs):
                # session 10 (F1): a COMPOUND sink (`{ bash; }`, `(bash)`, if/while/for/case) or a
                # function whose body runs a shell — its inner commands are the sink
                inner = _inner_calls(mc if mc.get("Type") != "CallExpr" else st.funcs[b][0],
                                     self.data if mc.get("Type") != "CallExpr" else st.funcs[b][1])
                if mc.get("Type") == "CallExpr":        # `g(){ "$@"; }; echo X | g bash`
                    inner = [(list(words[1:]) + iw[1:]) if str(iw[0]) in POSITIONAL_SPREAD and words[1:] else iw
                             for iw in inner]
                for iw in inner:
                    if piped_script(iw):
                        if transformed or generated:
                            raise Unjudged("a shell reads a script from a pipe the guard cannot read (it is "
                                           "generated or transformed upstream)")
                        if literal_src is not None:
                            check_text(literal_src, st.child(), self.depth + 1)
                    elif literal_src is not None and _may_execute(iw) and _reserved_text(literal_src, st):
                        raise Unjudged("a reserved command is piped into a program that may run it (%s)"
                                       % os.path.basename(str(iw[0])))
            if _G["loop"] and i and words:
                env = {}
                try:
                    uw = unwrap(list(words), env)
                except (Deny, Unjudged):
                    uw = words
                reads_script = piped_script(words) or (
                    uw and uw[0] in (".", "source") and uw[1:2] in (["/dev/stdin"], ["-"], ["/dev/fd/0"])) or \
                    (b == "parallel" and not uw)        # parallel with no command runs its stdin
                if reads_script and (transformed or generated):
                    raise Unjudged("a shell reads a script from a pipe the guard cannot read (it is generated "
                                   "or transformed upstream)")
                if cwd_in_git(st) and literal_src is None and (reads_script or (uw and _may_execute(uw))):
                    raise Unjudged("inside .git, a program runs what a pipe feeds it; the guard cannot judge it")
                if (transformed or generated) and not reads_script and uw and _may_execute(uw):
                    raise Unjudged("generated text is piped into a program that may run it (%s)"
                                   % os.path.basename(str(uw[0])))

                if literal_src is not None and not reads_script and uw and _may_execute(uw) and \
                        _reserved_text(literal_src, st):
                    raise Unjudged("a reserved command is piped into a program that may run it (%s)"
                                   % os.path.basename(uw[0]))
            saved = st.save()
            st.stdin_git = st.stdin_git or upstream_git
            prev_pipe = (st.pipe_literal, st.in_pipe)
            # the literal reaches THIS member only through tee/cat (pipe_src survives them)
            st.pipe_literal, st.in_pipe = (literal_src if i and pipe_src is not None else None), bool(i)
            try:
                self.cmd(m, st, pipe_src if i else None)
            finally:
                st.pipe_literal, st.in_pipe = prev_pipe
            if _G["loop"] and i and literal_src is not None and pipe_src is not None and b == "xargs":
                self.xargs_items(words, literal_src, st)        # session 9: the items it will pass, judged
            st.restore(saved)
            if any(names_git(resolve_vars(str(w), st)) for w in words[1:]):
                upstream_git = True
            if i == 0:
                pipe_src = words if b in ("echo", "printf") else None
                rw = _resolved_words(words, st)     # session 10: `echo "$1" | bash` in a call
                literal_src = echoed_text(rw) if b in ("echo", "printf") and rw is not None else None
                if literal_src is not None and pipe_src is not None:
                    pipe_src = rw
                generated = b == "xargs"
                transformed = b in DECODERS     # session 9: `base64 -d <<< … | sh`
                if b in st.funcs and len(words) == 1:      # session 10: a function that only echoes
                    body_, data_, _t = st.funcs[b]
                    lo = _literal_output(_src(body_, data_), st)
                    if lo is not None:
                        literal_src = lo
                        pipe_src = [W("printf"), W("%s"), W(lo)]
                if mc.get("Type") in ("Block", "Subshell"):     # session 9 (F10): `{ echo …; } | bash`
                    lo = _literal_output(_src(mc, self.data), st)
                    if lo is not None:
                        literal_src = lo
                        pipe_src = [W("printf"), W("%s"), W(lo)]
            else:
                passthrough = mc.get("Type") in ("Block", "Subshell") and all(
                    os.path.basename(str(iw[0])) in ("cat", "tee", "true", ":") for iw in _inner_calls(mc, self.data))
                if b not in ("tee", "cat") and not passthrough:
                    pipe_src = None
                if b and b not in ("tee", "cat") and not piped_script(words):
                    transformed = transformed or literal_src is not None
                    generated = generated or b == "xargs"

    def heredocs(self, s, redirs, st):
        """A heredoc body a local shell reads is run (GUARD_PY split_heredocs,
        227-256: a shell name on the redirect's line and no remote one); the
        $(…) of an unquoted body run wherever it goes (substs, above)."""
        for r in redirs:
            if r.get("Op") not in ("<<", "<<-") or not r.get("Hdoc"):
                continue
            line_no = (r.get("OpPos") or r.get("Pos") or {}).get("Line", 0)
            ln = self.lines[line_no - 1] if 0 < line_no <= len(self.lines) else ""
            try:
                ws = shlex.split(ln, posix=True)
            except ValueError:
                ws = ln.split()
            names = {os.path.basename(w) for w in ws}
            if names & (SHELLS | {"source", "."}) and not names & REMOTE:     # session 9: `source /dev/stdin <<EOF`
                check_text(_src(r["Hdoc"], self.data), st.child(), self.depth + 1)


# ---------------------------------------------------------------------------
# The guard's entry point
# ---------------------------------------------------------------------------

def judge(cmd, start=None, loop=None, env=None):
    """("allow", None) or ("deny", line) for one Bash command.

    The parse path judges by the rules above. When it cannot judge (no
    shfmt, an unparsable command, a nesting too deep, a word it cannot read):
    under the loop it REFUSES, naming the cause; interactively the regex
    stands in (GUARD_PY 1064-1084)."""
    e = os.environ if env is None else env
    loop = under_the_loop(e) if loop is None else loop
    if not isinstance(start, str) or not start:
        start = os.getcwd()
    _G.update(loop=loop, shfmt=shfmt_path(e), start=start, cmd=cmd, project=[], protected=[], configs=[], env=e)
    try:
        check_text(cmd, State(os.path.realpath(start) if os.path.isdir(start) else start))
        return ("allow", None)
    except Deny as d:
        return ("deny", deny_line(d.kind, d.what))
    except (Unjudged, TooDeep, RecursionError, Exception) as x:     # noqa: BLE001 — fail closed / fall back
        if loop:
            if isinstance(x, Unjudged):
                why = str(x)
            elif isinstance(x, TooDeep):
                why = "it nests commands deeper than the guard follows (%d levels)" % MAX_DEPTH
            else:
                why = "the guard failed: %s" % type(x).__name__
            return ("deny", deny_line("unjudged", why))
        hit = regex_verdict(cmd)
        return ("deny", deny_line(*hit)) if hit else ("allow", None)


def guard_main(raw):
    """deny-dangerous-commands.sh 76-80 + GUARD_PY 125-141: the payload on
    stdin (CLAUDE_TOOL_INPUT as the legacy fallback), the verdict, one line on
    stderr and exit 2 to refuse."""
    payload = raw if raw else os.environ.get("CLAUDE_TOOL_INPUT", "")
    if not payload:
        return ALLOW
    cmd, start = None, None
    try:
        data = json.loads(payload)
        if isinstance(data, dict):
            ti = data.get("tool_input") or {}
            cmd = ti.get("command") if isinstance(ti, dict) else None
            start = data.get("cwd")
    except ValueError:
        pass
    if cmd is None:
        cmd = payload
    if not isinstance(cmd, str) or not cmd.strip():
        return ALLOW
    verdict, line = judge(cmd, start)
    if verdict == "deny":
        sys.stderr.write(line + "\n")
        return REFUSE
    return ALLOW


# ---------------------------------------------------------------------------
# wrapup-nudge (wrapup-nudge.sh 1-199)
# ---------------------------------------------------------------------------

WRAPUP_MESSAGE = """[wrapup-nudge] The supervisor has requested WRAP-UP: this session is inside
its final minutes. At the take-control point the loop ENDS this turn itself,
and at the deadline it is killed — every uncommitted edit and background task
goes with it.

Stop expanding scope NOW. No new work, no new reviews, no memory writes.

Close out in this order, then end your turn:
  1. Write your verdict: artifacts/phase-update.json (the phase is not done —
     almost always right here), phase-approval.json, or project-complete.json.
  2. Run `phasekit verify` ONCE — the gate exactly as the
     commit runs it; a green verdict is reused by the commit, not repeated.
  3. End your turn without changing anything after a green verify.

The loop owns every commit: never run git commit, add, reset or stash yourself.
Partial, committed progress is the designed outcome here; a dead tree is not.
If you are a subagent: stop and return what you have to the main agent now.
"""


def _int(v):
    return int(v) if isinstance(v, str) and v.isdigit() else None


def _mtime(p):
    try:
        return int(os.stat(p).st_mtime)
    except OSError:
        return None


def _touch(p):
    try:
        with open(p, "a"):
            pass
        os.utime(p, None)
        return True
    except OSError:
        return False


def _newer(a, b):
    """bash `[[ a -nt b ]]`: a exists and (b does not, or a's mtime is later)."""
    try:
        ma = os.stat(a).st_mtime_ns
    except OSError:
        return False
    try:
        return ma > os.stat(b).st_mtime_ns
    except OSError:
        return True


def nudge_main(payload, now=None):
    """wrapup-nudge.sh (76-199): inert outside the loop; the session clock
    after a tool call; the wrap-up nudge once per iteration per agent
    (PreToolUse refuses once; PostToolUse repeats at most every 60 s)."""
    import time
    e = os.environ
    art, marker = e.get("PHASEKIT_ARTIFACTS_DIR", ""), e.get("PHASEKIT_ITER_MARKER", "")
    if not art or not os.path.isdir(art) or not marker or not os.path.isfile(marker):
        return ALLOW
    sentinel = e.get("PHASEKIT_WRAPUP_SENTINEL") or os.path.join(art, "wrapup-requested")
    deadline = _int(e.get("PHASEKIT_SESSION_DEADLINE", ""))
    if not os.path.isfile(sentinel):
        if deadline is None or "PostToolUse" not in payload:
            return ALLOW
    agent, event = "", ""
    if payload:
        try:
            data = json.loads(payload)
            if isinstance(data, dict):
                a = data.get("agent_id")
                a = "" if a is None or a is False else (a if isinstance(a, str) else json.dumps(a))
                agent = re.sub(r"[^A-Za-z0-9_.-]", "", a)[:64]
                ev = data.get("hook_event_name")
                event = ev if isinstance(ev, str) else ""
        except ValueError:
            pass
    now = int(time.time()) if now is None else now
    if not os.path.isfile(sentinel):
        if event != "PostToolUse":
            return ALLOW
        rem = deadline - now
        clock = os.path.join(art, "logs", ".clock-last." + (agent or "main"))
        every = 60 if rem <= 900 else 300
        if os.path.isfile(clock):
            then = _mtime(clock) or 0
            if now - then < every:
                return ALLOW
        try:
            os.makedirs(os.path.dirname(clock), exist_ok=True)
        except OSError:
            pass
        if not _touch(clock):
            return ALLOW
        ty = _int(e.get("PHASEKIT_TAKE_CONTROL_SECONDS", ""))
        ty = ty if ty and ty > 0 else None
        tb = _int(e.get("PHASEKIT_BUILDER_TAKE_CONTROL_SECONDS", ""))
        tb = tb if tb and tb > 0 else None
        if rem <= 0:
            msg = "[phasekit clock] This session's deadline has passed; the loop is ending the turn. Change nothing more."
        else:
            msg = "[phasekit clock] T-%ds (%d min) to this session's deadline." % (rem, (rem + 30) // 60)
            if ty:
                msg += " The loop takes control of the turn at T-%ds" % ty
                if tb and e.get("PHASEKIT_ITERATION_MODE", "") == "light":
                    msg += " (a light-mode build turn: at T-%ds)" % tb
                msg += (" and lands only what is verified by then — verdict written, `phasekit verify` green, "
                        "turn ended. Size the remaining work to the time.")
        sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                                            "additionalContext": msg}},
                                    ensure_ascii=False, separators=(",", ":")) + "\n")
        return ALLOW
    if not agent:
        mk = os.path.join(art, ".wrapup-nudge-sent")
        last = os.path.join(art, "logs", ".wrapup-nudge-last.main")
    else:
        mk = os.path.join(art, "logs", ".wrapup-nudge-sent." + agent)
        last = os.path.join(art, "logs", ".wrapup-nudge-last." + agent)
    if os.path.isfile(mk) and _newer(mk, marker):
        if event != "PostToolUse":
            return ALLOW
        then = _mtime(last)
        then = now if then is None else then
        if now - then < 60:
            return ALLOW
        if not _touch(last):
            return ALLOW
    else:
        try:
            os.makedirs(os.path.dirname(last), exist_ok=True)
        except OSError:
            pass
        if not _touch(mk):
            return ALLOW
        _touch(last)
    sys.stderr.write(WRAPUP_MESSAGE)
    return REFUSE


# ---------------------------------------------------------------------------
# The plugin dispatcher's duties and the guard probe (run-hook.sh 1-121)
# ---------------------------------------------------------------------------

def _hook_commands(settings):
    out = []
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    if not isinstance(hooks, dict):
        return out
    for groups in hooks.values():
        for g in groups if isinstance(groups, list) else []:
            for h in (g.get("hooks") or []) if isinstance(g, dict) else []:
                c = h.get("command") if isinstance(h, dict) else None
                if isinstance(c, str):
                    out.append(c)
    return out


def plugin_steps_aside(name):
    """run-hook.sh 94-121: only a phasekit project's sessions (and the loop's)
    are the plugin's business; a VENDORED project's own wiring of this hook
    (a hook COMMAND naming .claude/hooks/<name>.sh whose file exists) wins —
    never in a pinned project and never under a pinned loop."""
    project = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    top = git_out(["rev-parse", "--show-toplevel"], project) if os.path.isdir(project) else None
    if top:
        project = top
    pinned = os.path.isfile(os.path.join(project, ".phasekit-version"))
    if not os.environ.get("PHASEKIT_ARTIFACTS_DIR") and not os.environ.get("PHASEKIT_ENGINE_DOCS") and not pinned:
        return True
    hook = os.path.join(project, ".claude", "hooks", name + ".sh")
    settings = os.path.join(project, ".claude", "settings.json")
    if not os.environ.get("PHASEKIT_ENGINE_DOCS") and not os.path.exists(os.path.join(project, ".phasekit-version")) \
            and os.path.isfile(hook) and os.path.isfile(settings):
        try:
            with open(settings, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return False
        if any(".claude/hooks/%s.sh" % name in c for c in _hook_commands(data)):
            return True
    return False


PROBE_WIRING = (("PreToolUse", "deny-dangerous-commands"), ("PreToolUse", "wrapup-nudge"),
                ("PostToolUse", "wrapup-nudge"))


def probe_main(plugin_root):
    """run-hook.sh guard_probe (51-91): inert unless PHASEKIT_GUARD_PROBE names
    a file; proves the plugin's wiring and that the command guard refuses
    (`git reset --hard`; under the loop also `git commit`) through the
    dispatcher a tool call takes, writes "<token> ok" and BLOCKS the prompt.
    C1: the Stop wiring is retired; the hooks are this module (no jq). C1
    stage 3B (design 5.1): under the loop the probe also requires a usable
    shfmt and that the guard ALLOWS a plain read (`git status`)."""
    _drain()
    probe = os.environ.get("PHASEKIT_GUARD_PROBE", "")
    if not probe:
        return ALLOW

    def fail(why):
        try:
            with open(probe, "w") as f:
                f.write("FAIL %s\n" % why)
        except OSError:
            pass
        sys.stderr.write("phasekit guard probe: FAILED — %s\n" % why)
        return REFUSE

    here = os.path.join(plugin_root, "hooks")
    run_hook = os.path.join(here, "run-hook.sh")
    if not os.path.isfile(run_hook):
        return fail("the dispatcher run-hook.sh is missing at %s" % here)
    try:
        with open(os.path.join(here, "hooks.json"), encoding="utf-8") as f:
            hj = json.load(f)
    except (OSError, ValueError):
        hj = {}
    for ev, h in PROBE_WIRING:
        cmds = []
        for g in ((hj.get("hooks") or {}).get(ev) or []) if isinstance(hj, dict) else []:
            for x in (g.get("hooks") or []) if isinstance(g, dict) else []:
                if isinstance(x, dict) and isinstance(x.get("command"), str):
                    cmds.append(x["command"])
        if not any(re.search(r'run-hook\.sh"? ' + re.escape(h) + "$", c) for c in cmds):
            return fail("hooks.json does not wire %s on %s" % (h, ev))
    pwd = os.getcwd()
    env = dict(os.environ)
    env.setdefault("PHASEKIT_ENGINE_DOCS", here)
    if not env.get("PHASEKIT_ENGINE_DOCS"):
        env["PHASEKIT_ENGINE_DOCS"] = here
    env["CLAUDE_PROJECT_DIR"] = pwd
    env.pop("PHASEKIT_GUARD_PROBE", None)

    def refused(command):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": pwd})
        try:
            r = subprocess.run(["bash", run_hook, "deny-dangerous-commands"], input=payload, text=True,
                               capture_output=True, env=env, timeout=60)
            return r.returncode
        except Exception:       # noqa: BLE001
            return -1
    if os.environ.get("PHASEKIT_ARTIFACTS_DIR") and os.environ.get("PHASEKIT_ITER_MARKER"):
        # NEW (C1 stage 3B, design 5.1): under the loop the guard REQUIRES the
        # parser — without it every Bash call of the session would be refused
        # (fail-closed), so the turn is refused at its start instead. The guard
        # must also ALLOW a plain read: a guard that refuses everything passes
        # the two refusals below and proves nothing.
        if not shfmt_path(env):
            return fail("no usable shell parser under the loop: shfmt (mvdan/sh v3.15.0) is not installed — "
                        "PHASEKIT_SHFMT is unset or unusable and no shfmt is on PATH (the runner image ships "
                        "/usr/local/bin/shfmt); without it every Bash call would be refused")
        rc = refused("git status")
        if rc != 0:
            return fail("the command guard cannot judge commands under the loop: it refused the read "
                        "'git status' (exit %s) — check shfmt (%s)" % (rc, shfmt_path(env)))
    rc = refused("git reset --hard HEAD")
    if rc != 2:
        return fail("the command guard did not refuse 'git reset --hard' (exit %s)" % rc)
    if os.environ.get("PHASEKIT_ARTIFACTS_DIR") and os.environ.get("PHASEKIT_ITER_MARKER"):
        rc = refused("git commit -m probe")
        if rc != 2:
            return fail("the command guard did not refuse 'git commit' under the loop (exit %s)" % rc)
    try:
        with open(probe, "w") as f:
            f.write("%s ok\n" % os.environ.get("PHASEKIT_GUARD_PROBE_TOKEN", ""))
    except OSError:
        return fail("could not write %s" % probe)
    sys.stderr.write("phasekit guard probe: ok — the plugin's hooks are loaded and the guard refuses (this probe "
                     "prompt is blocked; no model call)\n")
    return REFUSE


def run_hook(name):
    raw = _drain()
    if name == "deny-dangerous-commands":
        return guard_main(raw)
    if name == "wrapup-nudge":
        return nudge_main(raw)
    return ALLOW        # require-verdict (retired) and any unknown name


def main(argv):
    """`python3 -I -B -c <boot> ROOT plugin|direct NAME` — ROOT holds this
    package (the plugin's root through its link, or the engine/project
    root); `plugin` is plugin/hooks/run-hook.sh, `direct` a vendored
    project's .claude/hooks/<name>.sh."""
    if len(argv) < 3:
        _drain()
        return ALLOW
    root, mode, name = argv[0], argv[1], argv[2]
    try:
        if mode == "plugin":
            if name == "guard-probe":
                return probe_main(root)
            if name not in HOOK_NAMES:
                _drain()
                return ALLOW
            if plugin_steps_aside(name):
                _drain()
                return ALLOW
        return run_hook(name)
    except Exception as x:      # noqa: BLE001 — a hook never wedges a session; the guard fails closed
        if name == "deny-dangerous-commands" and under_the_loop():
            sys.stderr.write(deny_line("unjudged", "the guard failed: %s" % type(x).__name__) + "\n")
            return REFUSE
        return ALLOW
