"""The LEARNINGS rotation — rotate_learnings' heredoc at 395cd98
(run-until-done.sh lines 1894-2081, the body between the markers, `<<'ROTATE_PY'`), moved verbatim. Run as a
program: `python3 -m phasekit_core.learnings <budget> <scratch>` with the
project as the working directory (the bash ran `python3 -` the same way);
refusals.rotate_learnings is its one caller."""
import os, re, shutil, subprocess, sys, tempfile

budget, scratch = int(sys.argv[1]), sys.argv[2]
ACTIVE, ARCHIVE = "docs/LEARNINGS.md", "docs/LEARNINGS-ARCHIVE.md"
BATCH = "## Moved from docs/LEARNINGS.md by the phasekit loop (oldest first)\n\n"
SEED = ("# Learnings archive\n\nEntries the phasekit loop moved out of `docs/LEARNINGS.md`, whole and\n"
        "oldest first, to keep that file within its budget. Cold history: no session\n"
        "is asked to read this file.\n")
# v0.19.6: a priority-ordered file (the marker in its preamble) loses its
# lowest-ranked entries, from the bottom.
MARKER = re.compile(r"<!--\s*phasekit:\s*learnings\s+priority-ordered\s*-->")
BATCH_P = "## Moved from docs/LEARNINGS.md by the phasekit loop (lowest-ranked)\n\n"
SEED_P = ("# Learnings archive\n\nEntries the phasekit loop moved out of `docs/LEARNINGS.md`, whole, to\n"
          "keep that file within its budget (the lowest-ranked entries of a file kept\n"
          "in priority order). Cold history: no session is asked to read this file.\n")


def dec(b):
    return b.decode("utf-8", "surrogateescape")


def enc(s):
    return s.encode("utf-8", "surrogateescape")


def lines_of(text):
    return re.findall(r"[^\n]*\n|[^\n]+$", text)


def region_start(lines):
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith("<!-- entries below"):
            return i + 1
    fence, front = False, 0
    if lines and lines[0].rstrip("\r\n") == "---":   # YAML front matter is preamble
        for i in range(1, len(lines)):
            if lines[i].rstrip("\r\n") in ("---", "..."):
                front = i + 1
                break
    for i, ln in enumerate(lines):
        if i < front:
            continue
        s = ln.rstrip("\r\n")
        if s.lstrip().startswith(("```", "~~~")):
            fence = not fence
        elif not fence and s == "---" and (i == 0 or not lines[i - 1].strip()):
            return i + 1
    for i in range(front, len(lines)):
        if lines[i].strip():
            return i + 1 if lines[i].startswith("# ") else front
    return front


def entry_starts(region, test):
    fence, out = False, []
    for j, ln in enumerate(region):
        s = ln.rstrip("\r\n")
        if s.lstrip().startswith(("```", "~~~")):
            fence = not fence
        elif not fence and test(s):
            out.append(j)
    return out


def write(path, text, scratch):
    os.makedirs(scratch, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=scratch, prefix="learnings-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(enc(text))
        if os.path.exists(path):
            shutil.copymode(path, tmp)
        else:
            um = os.umask(0)
            os.umask(um)
            os.chmod(tmp, 0o666 & ~um)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


data = open(ACTIVE, "rb").read()
if len(data) <= budget:
    sys.exit(0)
text = dec(data)
lines = lines_of(text)
rs = region_start(lines)
region = lines[rs:]
# Sections when the first entry is a `## ` heading (its bullets ride with
# it); otherwise every top-level bullet AND every `## ` heading starts one,
# so a heading added below a bullet file never freezes the bullets above it.
def is_bullet(s):
    return s.startswith(("- ", "* ")) or s in ("-", "*")


def starts_entry(s):
    return s.startswith("## ") or is_bullet(s)


starts = entry_starts(region, starts_entry)
if starts and region[starts[0]].startswith("## "):
    def starts_entry(s):
        return s.startswith("## ")
    starts = entry_starts(region, starts_entry)
if len(starts) < 2:
    print(f"docs/LEARNINGS.md is {len(data)} bytes, over its {budget}-byte budget, "
          f"but has {len(starts)} movable entr{'y' if len(starts) == 1 else 'ies'}; nothing moved")
    sys.exit(0)
pre_lines = lines[:rs] + region[:starts[0]]
pre = "".join(pre_lines)
bounds = starts + [len(region)]
entries = ["".join(region[bounds[k]:bounds[k + 1]]) for k in range(len(starts))]
n = len(entries)


def priority_ordered(pre_lines):
    fence = False
    for ln in pre_lines:
        s = ln.strip()
        if s.startswith(("```", "~~~")):
            fence = not fence
        elif not fence and MARKER.fullmatch(s):
            return True
    return False


priority = priority_ordered(pre_lines)
total, k = len(data), 0
while total > budget and k < n - 1:
    total -= len(enc(entries[n - 1 - k] if priority else entries[k]))
    k += 1
if priority:
    # moved = the k lowest-ranked (bottom) entries; the top one never moves
    batch, seed, cut = BATCH_P, SEED_P, n - k
    kept, moved = "".join(entries[:cut]), "".join(entries[cut:])
    assert pre + kept + moved == text, "rotation would not conserve the file"
else:
    batch, seed = BATCH, SEED
    moved, kept = "".join(entries[:k]), "".join(entries[k:])
    assert pre + moved + kept == text, "rotation would not conserve the file"
new_active = pre + kept

archive = ARCHIVE
if not os.path.exists(archive):
    variants = sorted(n for n in os.listdir("docs")
                      if n.lower() == "learnings-archive.md" and n != "LEARNINGS-ARCHIVE.md")
    if len(variants) == 1:
        archive = "docs/" + variants[0]
if os.path.islink(archive):
    print(f"{archive} is a symlink; nothing moved")
    sys.exit(0)
if subprocess.run(["git", "check-ignore", "-q", "--", archive],
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
    print(f"{archive} is ignored by git, so moved entries would never be committed; nothing moved")
    sys.exit(0)
old = dec(open(archive, "rb").read()) if os.path.exists(archive) else seed
# The archive is written first: a kill between the two writes leaves the
# entries in BOTH files (never in neither). The rerun recognises its own
# block — the entries after the archive's LAST loop batch heading (either
# order's) — and appends only the moved entries that block does not already
# hold. v0.19.6 (review): matched by whole entry, not by a prefix/suffix
# run, so a session's write between the kill and the rerun (a new entry at
# the end, a lower-ranked insert, a tightened entry) never duplicates the
# block; matched on the archive as read, so an unterminated last entry
# still matches.
moved_entries = entries[cut:] if priority else entries[:k]
held = set()
tail_at = max(old.rfind("\n" + BATCH), old.rfind("\n" + BATCH_P))
if tail_at >= 0:
    hdr = BATCH if old.startswith(BATCH, tail_at + 1) else BATCH_P
    tl = lines_of(old[tail_at + 1 + len(hdr):])
    ts = entry_starts(tl, starts_entry) + [len(tl)]
    held = {"".join(tl[ts[i]:ts[i + 1]]) for i in range(len(ts) - 1)}
pending = [e for e in moved_entries if e not in held]
if len(pending) == len(moved_entries):
    add = "\n" + batch + "".join(pending)
else:
    add = "".join(pending)
if add:
    if old and not old.endswith("\n"):
        old += "\n"
    write(archive, old + add, scratch)
write(ACTIVE, new_active, scratch)
which = "lowest-ranked" if priority else "oldest"
print(f"docs/LEARNINGS.md was {len(data)} bytes (budget {budget}): moved its {k} {which} "
      f"entr{'y' if k == 1 else 'ies'} to {archive}; it is now {len(enc(new_active))} bytes")
