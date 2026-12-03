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
    if kind == "unjudged":
        # NEW (C1 stage 3, design §5): the fail-closed refusal under the loop.
        return ("phasekit: the loop owns every commit — the command guard cannot judge this command (%s), so "
                "under the loop it is refused; run it with plain literal command words and git arguments, or "
                "write your verdict instead (artifacts/phase-update.json, phase-approval.json or "
                "project-complete.json) and the loop commits it, verify-gated." % what)
    return ("Blocked dangerous command pattern: %s — destructive, so refused in every session (an ordinary "
            "write such as a plain git push is not)." % what)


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
    for p in node.get("Parts") or []:
        t = p.get("Type")
        if t == "Lit":
            raw = p.get("Value", "")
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
            parts.append(v)
            chunks.extend((c, False) for c in v)
        elif t == "DblQuoted":
            for q in p.get("Parts") or []:
                if q.get("Type") == "Lit":
                    v = _unescape(q.get("Value", ""), dq=True)
                    chunks.extend((c, False) for c in v)
                else:
                    v = _src(q, data)
                    chunks.append((v, None))
                    lit = False
                parts.append(v)
        else:
            v = _src(p, data)
            parts.append(v)
            chunks.append((v, None))
            lit = False
    w = W("".join(parts), lit)
    if braces and _find_brace(chunks):
        w = W(w, False, True)
        w.alts = None
        if lit:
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

SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "ash", "mksh"}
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
                    words = words[:j] + [W(s) for s in split] + words[j + drop:]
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
            if k > j:
                return _as_body(words[j:k])
            inputs = [w for w in words[k:] if w not in PARALLEL_SEPS]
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
            words = words[skip_opts(words, 1, ("-w", "-E", "--timeout", "--conflict-exit-code")) + 1:]; continue
        if b == "xargs":
            env["__XARGS__"] = "1"
            for k, a in enumerate(words[1:], 1):     # session 7: the -I/-i/--replace placeholder
                if a == "-I" and k + 1 < len(words):
                    env["__XARGS_REPL__"] = str(words[k + 1])
                elif a.startswith("-I") and len(a) > 2:
                    env["__XARGS_REPL__"] = a[2:]
                elif a == "-i" or a == "--replace":
                    env["__XARGS_REPL__"] = "{}"
                elif a.startswith("--replace="):
                    env["__XARGS_REPL__"] = a.split("=", 1)[1]
                elif a.startswith("-i") and len(a) > 2:
                    env["__XARGS_REPL__"] = a[2:]
                elif not a.startswith("-"):
                    break
            words = words[skip_opts(words, 1, ("-I", "-n", "-P", "-L", "-d", "-s", "-a", "-E", "--max-args",
                                               "--max-procs", "--delimiter", "--arg-file")):]; continue
        break
    return words


ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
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
                 "checkout-index", "filter-branch", "filter-repo", "fast-import", "prune", "mergetool"}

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

OPT_ARG = {"-m", "--message", "-F", "--file", "-C", "-c", "--reuse-message", "--reedit-message", "--author",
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
    if sub == "commit" and "--dry-run" in [a for i, a in enumerate(rest)
                                          if i == 0 or rest[i - 1] not in OPT_ARG]:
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

    def child(self, cwd=None, unknown=False):
        """A subshell's state; `unknown` (C1 stage 4, G3): its cwd is not one
        the walk can name (chroot, systemd-run, ssh's remote shell)."""
        c = State(None if unknown else self.cwd if cwd is None else cwd, self.new_repos, self.aliases,
                  self.vars, None if unknown else self.oldpwd)
        c.git_config_env = self.git_config_env
        return c

    def save(self):
        return (self.cwd, self.oldpwd, list(self.dirs), dict(self.vars))

    def restore(self, saved):
        self.cwd, self.oldpwd, self.dirs, self.vars = saved[0], saved[1], list(saved[2]), dict(saved[3])


VAR_REF = re.compile(r"\$\{(!?)([A-Za-z_][A-Za-z0-9_]*)(?:\[([0-9]+)\])?(?:(:?[-=])([^}]*))?\}"
                     r"|\$([A-Za-z_][A-Za-z0-9_]*)")
UNKNOWN_VAR = "$__unknown"


def resolve_vars(text, st):
    """THE variable resolution of the walk (C1 stage 4, session 6; one path
    since session 7 — cd targets, redirect targets, rm targets and every
    GIT_DIR_WRITERS argument go through it): `text` with what the walk can
    name substituted — PWD and OLDPWD from its state; a name this command set
    (`D=…`, `export/declare/local/readonly D=…`, `D+=…`, `read D <<< …`,
    `printf -v D …`, `a=(…)` as `${a[N]}`, one level of `${!ref}`) from its
    value; `${X:-d}` / `${X-d}`. A name the walk tracks but cannot name
    becomes `$__unknown` (never the hook's own environment); any other `$NAME`
    is left for expand()."""
    def val(name):
        if name == "PWD":
            return st.cwd, True
        if name == "OLDPWD":
            return st.oldpwd, True
        if name in st.vars:
            return st.vars[name], True
        return None, False

    def sub(m):
        if m.group(6):
            name, excl, idx, op, dflt = m.group(6), "", None, None, None
        else:
            excl, name, idx, op, dflt = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)
        if excl:
            ref, known = val(name)
            if not known:
                return m.group(0)
            if ref is None or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", ref):
                return UNKNOWN_VAR
            name = ref
        key = "%s[%s]" % (name, idx) if idx not in (None, "0") or (idx == "0" and name + "[0]" in st.vars) \
            else name
        v, known = val(key)
        if not known:
            return UNKNOWN_VAR if excl or idx is not None else m.group(0)
        if v is None or (v == "" and op == ":-"):
            if op in (":-", "-") and v is None and dflt is not None and "$" not in dflt:
                return dflt
            return UNKNOWN_VAR if v is None else v
        return v
    return VAR_REF.sub(sub, text)


def cd_target(tgt, st):
    """Where `cd TGT` goes (None: the walk cannot follow it). `-`, `~-`,
    `$OLDPWD`, `$OLDPWD/<rest>`, `${OLDPWD:-x}` are the previous directory
    (session 6, review G5); a variable this command assigned is its value."""
    t = str(tgt)
    if t == "-":
        return st.oldpwd
    if t == "~-" or t.startswith("~-/"):
        if st.oldpwd is None:
            return None
        t = st.oldpwd + t[2:]
    elif "$" in t:
        t = resolve_vars(t, st)
    elif not getattr(tgt, "lit", True):
        return None
    return expand(t, st.cwd)


def _nonlit(words):
    return [w for w in words if not getattr(w, "lit", True)]


def _brace_why(w, what):
    """The refusal cause for a word that holds a brace expansion (G1), or None."""
    if getattr(w, "brace", False):
        return ("%s holds a brace expansion ({a,b} or {a..b}) the shell expands at run time; "
                "the guard cannot judge what runs" % what)
    return None


def check_git(words, st, env, depth):
    """GUARD_PY check_git (647-749). C1 (row 1300), under the loop: a
    subcommand word, a `-c` value, or an argument of a subcommand that can
    write, that is not a plain literal cannot be judged; a bare `git` fed its
    arguments by xargs neither."""
    args = words[1:]
    gdir, cdir, configs, i = env.get("GIT_DIR"), st.cwd, [], 0
    if env.get("__CWD__"):
        cdir = expand(env["__CWD__"], cdir)
    if env.get("__NOCWD__"):
        cdir = None
    while i < len(args):
        a = args[i]
        if a in GIT_OPT_WITH_ARG and i + 1 < len(args):
            v = args[i + 1]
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
        if repl and repl in sub:
            raise Unjudged("the git subcommand is not a literal (an xargs placeholder %s fills it); the guard "
                           "cannot judge what runs" % repl)
        if st.git_config_env or any(k in GIT_CONFIG_ENV or k.startswith(GIT_CONFIG_ENV_PREFIXES) for k in env):
            raise Unjudged("git configuration injected on the command line (GIT_CONFIG_PARAMETERS / "
                           "GIT_CONFIG_COUNT / GIT_CONFIG_KEY_*); the guard cannot judge the alias")
    if _G["loop"] and not getattr(sub, "lit", True):
        raise Unjudged(_brace_why(sub, "the git subcommand")
                       or "the git subcommand is not a literal; the guard cannot judge what runs")
    if depth < 4:
        alias = None
        for c in configs:
            if c.startswith("alias." + sub + "="):
                alias = c.split("=", 1)[1]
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
    what = "git " + what
    proj = project()
    if gdir:
        target = expand(gdir, cdir if cdir is not None else "/")
        tc = common_dir(target) if target else None
        if target and os.path.isdir(target) and tc is None:
            tc = os.path.realpath(target)
        if proj and tc and tc != proj:
            return
        raise Deny("loop", what)
    if cdir is None:
        if None in st.new_repos:
            return
        raise Deny("loop", what)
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
    raise Deny("loop", what)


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


def check_words(words, herestrings, st, depth):
    """GUARD_PY check_words (866-987). `herestrings` are the command's <<<
    words (the old lexer carried them as marked words). C1 (row 1300), under
    the loop: a command word that is not a plain literal — `$G`, `${GIT:-git}`,
    `$(which git)`, `git$(true)` — is judged as git when a git subcommand
    follows (the v0.18.3 rule, now seeing the whole word) and is otherwise
    refused: the guard cannot judge what runs."""
    env = {}
    words = unwrap(list(words), env)
    if not words:
        return
    if env.get("__NOCWD__"):
        st = st.child(unknown=True)
    if (os.path.basename(words[0]) in SHELLS and not any(
            w == "-c" or (w.startswith("-") and not w.startswith("--") and "c" in w[1:]) for w in words[1:])) \
            or (words[0] in (".", "source") and words[1:2] in (["/dev/stdin"], ["-"], [])):
        for h in herestrings:
            check_text(h, st.child(), depth + 1)
    w0 = words[0]
    b = os.path.basename(w0)
    if b == "shred":
        raise Deny("destructive", "shred")
    if b == "rm":
        hit = rm_destroys_repo(words, st)
        if hit:
            raise Deny("destructive", hit)
        # NEW (C1 stage 4, G1): a recursive rm's brace-expanded target is
        # judged above as bash expands it; under the loop it is also refused.
        if _G["loop"] and any(getattr(w, "brace", False) for w in words[1:]) and \
                any(w.startswith("-") and not w.startswith("--") and "r" in w[1:].lower() or w == "--recursive"
                    for w in words[1:]):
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
    if _G["loop"] and b in GIT_DIR_WRITERS:
        for t in GIT_DIR_WRITERS[b](words[1:]):
            if writes_git_dir(t, st):
                raise Deny("loop", "%s … %s" % (b, t))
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
                    check_text(words[j + 1], st.child(), depth + 1)
                return
            j += 1
        return
    if b == "eval":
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
                check_words(words[j + 1:], [], st.child(), depth + 1)
                return
        return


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
    return pos[:1] + _outputs(args, ("-o", "--output"))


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
    "ln": lambda a: _target_dir(a, ("-S", "--suffix")),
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
    t = expand(target, st.cwd)
    if t is None:
        return st.cwd is None and not os.path.isabs(target) and "$" not in target and \
            ".git" in target.split("/")
    rp = os.path.realpath(t)
    dot = os.path.join(top, ".git")
    return any(_under(rp, g) for g in gits) or os.path.normpath(t) == dot or rp == os.path.realpath(dot)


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
    if getattr(w, "lit", True):
        return writes_git_dir(text, st)
    if "$(" in text or "`" in text:
        raise Unjudged("a redirection target holds a command substitution; the guard cannot judge where it writes")
    t = resolve_vars(text, st)
    if "$" not in t or expand(t, st.cwd) is not None:
        return writes_git_dir(t, st)
    return ".git" in t.split("/")


def echoed_text(words):
    """GUARD_PY echoed_text (989-999)."""
    b = os.path.basename(words[0])
    args = words[1:]
    if b == "echo":
        return " ".join(a for a in args if a not in ("-e", "-n", "-E")).replace("\\n", "\n")
    if not args:
        return ""
    fmt, vals = args[0], list(args[1:])
    out = re.sub(r"%[sbdq]", lambda m: vals.pop(0) if vals else "", fmt)
    return out.replace("\\n", "\n").replace("\\t", "\t")


def piped_script(words):
    """GUARD_PY piped_script (1001-1018)."""
    env = {}
    try:
        w = unwrap(list(words), env)
    except (Deny, Unjudged):
        return False
    if not w or os.path.basename(w[0]) not in SHELLS:
        return False
    rest = w[1:]
    j = 0
    while j < len(rest) and rest[j][:1] in ("-", "+") and rest[j] != "-":
        if rest[j] in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
            j += 2; continue
        if not rest[j].startswith("--") and "c" in rest[j][1:]:
            return j + 1 >= len(rest)
        j += 1
    return j >= len(rest) or rest[j] in ("-", "/dev/stdin", "/dev/fd/0")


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
            if not c.get("Args"):
                self.assigns(c.get("Assigns") or [], st)
            else:
                self.binds([word(a, self.data, braces=False) for a in c.get("Args") or []], here, st)
            if pipe_src and words and piped_script(words):
                check_text(echoed_text(pipe_src), st.child(), self.depth + 1)
            if words:
                check_words(words, here, st, self.depth)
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
            self.stmts(c.get("Cond") or [], st)
            self.stmts(c.get("Do") or [], st)
        elif t == "ForClause":
            self.substs(c.get("Loop"), st)
            name = ((c.get("Loop") or {}).get("Name") or {}).get("Value")
            if name:
                st.vars[name] = None        # session 7: the loop variable is not the value it had before
            self.stmts(c.get("Do") or [], st)
        elif t == "CaseClause":
            self.substs(c.get("Word"), st)
            for item in c.get("Items") or []:
                self.substs(item.get("Patterns"), st)
                self.stmts(item.get("Stmts") or [], st)
        elif t == "FuncDecl":
            self.stmt(c["Body"], st)
        elif t in ("TimeClause", "CoprocClause"):
            if c.get("Stmt"):
                self.stmt(c["Stmt"], st)
        elif t == "DeclClause":     # session 7: export/declare/local/readonly/typeset set names
            self.substs(c, st)
            variant = (c.get("Variant") or {}).get("Value", "")
            self.assigns(c.get("Args") or [], st, export=variant == "export")
        else:   # TestClause, ArithmCmd, LetClause, TestDecl: only what they expand runs
            self.substs(c, st)
        self.heredocs(s, redirs, st)

    def assigns(self, assigns, st, export=False):
        """`NAME=value` that persists in the shell (no command; or a
        declaration — export/declare/local/readonly/typeset): the walk keeps
        the value when it can name it (session 6), else marks the name unknown.
        Session 7: `+=` appends to a known value, an array `a=(…)` keeps each
        literal element as `a[N]` (and `a` as `a[0]`); an exported
        GIT_CONFIG_* name is remembered (check_git)."""
        for a in assigns:
            name = (a.get("Name") or {}).get("Value", "")
            if not name:
                continue            # a declaration's option word (-r, -x)
            if export and (name in GIT_CONFIG_ENV or name.startswith(GIT_CONFIG_ENV_PREFIXES)):
                st.git_config_env = True
            if a.get("Index") is not None:
                st.vars[name] = None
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
            if len(names) == 1 and len(here) == 1 and getattr(here[0], "lit", True) and "-a" not in words:
                st.vars[names[0]] = str(here[0]).strip(" \t\n")
            else:
                for n in names:
                    st.vars[n] = None
        elif b == "printf" and len(words) >= 4 and words[1] == "-v":
            vals = words[2:]
            if all(getattr(w, "lit", True) for w in vals[1:]):
                st.vars[str(words[2])] = echoed_text([W("printf")] + list(words[3:]))
            else:
                st.vars[str(words[2])] = None
        elif b in ("mapfile", "readarray", "getopts"):
            for w in words[1:]:
                if not w.startswith("-") and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(w)):
                    st.vars[str(w)] = None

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
        for i, m in enumerate(members):
            saved = st.save()
            self.cmd(m, st, pipe_src if i else None)
            st.restore(saved)
            mc = m.get("Cmd") or {}
            words = [word(a, self.data) for a in mc.get("Args") or []] if mc.get("Type") == "CallExpr" else []
            b = os.path.basename(words[0]) if words else ""
            if i == 0:
                pipe_src = words if b in ("echo", "printf") else None
            elif b not in ("tee", "cat"):
                pipe_src = None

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
            if names & SHELLS and not names & REMOTE:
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
