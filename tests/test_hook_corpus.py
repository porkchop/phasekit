#!/usr/bin/env python3
"""The command guard's corpus (C1 stage 3; design §5, §8 "the hook corpus").

The guard moved from a hand tokenizer (.claude/hooks/deny-dangerous-commands.sh
at 395cd98) to mvdan/sh's AST (`shfmt --to-json`, phasekit_core/hooks.py).
This module holds it to three facts:

1. BASH_CORPUS — every command the guard tests sent to the bash guard
   (tests/test_guard_scope.py, tests/test_loop_owns_commits.py; recorded by
   running them against the 395cd98 hook, de-duplicated by command, session
   and cwd), with the bash guard's OWN verdict: allowed, or refused with its
   exact line. The parser-based guard must give the same verdict and the
   same line, byte for byte (the two templates below are copied from the
   bash `_deny`, not from the module under test). Left out: the no-python3
   runs (C1-DEVIATION 9), the legacy CLAUDE_TOOL_INPUT payload and a
   configured-alias fixture (both judged by their own tests).
2. DECLARED_CHANGES — the five corpus commands whose verdict changed on
   purpose: under the loop a command the guard cannot judge is refused
   naming the cause (it fell back to a regex before), `$EDITOR notes.md`
   (a command word that is not a literal), and one the old regex fallback
   named `git (write)` that the parse now names exactly.
3. ROW_1300 — the shapes queue row 1300 declined twice in v0.18.3 (an
   unquoted substitution as or in the command word or a protected argument;
   case-pattern and ${…} parens that unbalanced the old cwd stack): each the
   bash guard allowed, each now refused.

4. REVIEW_GUARD (C1 stage 4) — the fresh-context review's guard bypasses
   G1-G5 (brace expansion, trap actions, unstripped wrappers, .git writes by
   other tools, `cd $OLDPWD`), each refused under the loop with its cause
   named, and their neighbours that stay allowed. No old answer changed.

Plus fail-closed: with no shfmt the loop refuses EVERY command (the cause
named) and an interactive session falls back to the destructive regex — this
runs without shfmt. The corpus classes need shfmt and SKIP without it
(PHASEKIT_SHFMT=<path> or shfmt on PATH; the runner image installs v3.15.0).

Run from the repo root: python3 -m unittest tests.test_hook_corpus
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
import _suite_tmp  # noqa: F401  (every test under its own TMPDIR; tests/_suite_tmp.py)

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from phasekit_core import hooks  # noqa: E402

SHFMT = hooks.shfmt_path()
NEEDS_SHFMT = ("needs shfmt (design 5.1): shfmt (mvdan/sh v3.15.0) is not available — set PHASEKIT_SHFMT=<path> or put shfmt "
               "on PATH; the parser-based guard's corpus needs it (the fail-closed class runs without it)")
NO_SHFMT = "/nonexistent/shfmt"

# The bash guard's two refusal lines (deny-dangerous-commands.sh _deny, 92-100 at 395cd98).
BASH_LINES = {
    "loop": ("phasekit: the loop owns every commit — `%s` writes this repository's history, refs or index, so it "
             "is refused; write your verdict instead (artifacts/phase-update.json, phase-approval.json or "
             "project-complete.json) and the loop commits it, verify-gated."),
    # C1 stage 4, session 9 — DECLARED wording changes (verdicts unchanged): the
    # bash's "destructive" overstated (F17), and fetch/pull carry their own
    # reason (O11). Every other byte of both lines is the bash's.
    "destructive": ("Blocked dangerous command pattern: %s — destroys this repository's history or tree, so refused "
                    "in every session (an ordinary write such as a plain git push is not)."),
    "remote": ("phasekit: the loop owns every commit — `%s`: the container is offline and the loop owns the refs; "
               "a fetch/pull/clean writes refs or the worktree, so it is refused; write your verdict instead "
               "(artifacts/phase-update.json, phase-approval.json or project-complete.json) and the loop commits it, "
               "verify-gated."),
}
UNJUDGED = "the command guard cannot judge this command ("

# (command, under the loop, cwd ({other} or None = the project), env overrides,
#  the bash guard's verdict: None = allowed, (kind, what) = refused)
BASH_CORPUS = [
    # test_loop_owns_commits.GuardAllowsReadOnlyGit
    ('git -C {other} commit -qm x', True, None, None, None),
    ('cd {other} && git add -A && git commit -qm x', True, None, None, None),
    ('d=/tmp/pk-guard-scratch-$$ && mkdir -p $d && cd $d && git init -q && git commit -qm x', True, None, None, None),
    ('git --git-dir={other}/.git commit -m x', True, None, None, None),
    ('git init -q sub/nested && git -C sub/nested commit -m x', True, None, None, None),
    ('git status', True, None, None, None),
    ('git status --porcelain', True, None, None, None),
    ('git diff', True, None, None, None),
    ('git diff --cached HEAD', True, None, None, None),
    ('git log --oneline -5', True, None, None, None),
    ("git log --grep='#12' --format=%s", True, None, None, None),
    ('git show HEAD:src.txt', True, None, None, None),
    ('git show HEAD:src.txt > src.txt', True, None, None, None),
    ('git grep -n foo', True, None, None, None),
    ('git blame f', True, None, None, None),
    ('git ls-files', True, None, None, None),
    ('git rev-parse HEAD', True, None, None, None),
    ('git rev-list --count HEAD', True, None, None, None),
    ('git cat-file -p HEAD', True, None, None, None),
    ('git merge-base A B', True, None, None, None),
    ('git branch', True, None, None, None),
    ('git branch -a', True, None, None, None),
    ("git branch --list 'iter/*'", True, None, None, None),
    ('git branch --show-current', True, None, None, None),
    ('git branch --contains HEAD', True, None, None, None),
    ('git stash list', True, None, None, None),
    ('git stash show', True, None, None, None),
    ('git worktree list', True, None, None, None),
    ('git tag -l', True, None, None, None),
    ("git tag --list 'v*'", True, None, None, None),
    ('git describe --tags', True, None, None, None),
    ('git remote -v', True, None, None, None),
    ('git config --get user.name', True, None, None, None),
    ('git checkout', True, None, None, None),
    ('git commit --help', True, None, None, None),
    ('git add -h', True, None, None, None),
    ('git status 2>&1 | head', True, None, None, None),
    ('git branch 2>/dev/null', True, None, None, None),
    ('git for-each-ref refs/heads', True, None, None, None),
    ('git reflog', True, None, None, None),
    ("grep -rn 'git commit' docs", True, None, None, None),
    ("echo 'use git add to stage'  # git commit", True, None, None, None),
    ('bash scripts/phasekit.sh verify', True, None, None, None),
    ('python3 -m unittest', True, None, None, None),
    ("cat > notes.sh <<'EOF'\ngit commit -m x\nEOF", True, None, None, None),
    ('ssh host bash <<EOF\ngit commit -m x\nEOF', True, None, None, None),
    ('bash x.sh', True, None, None, None),
    ('git tag --sort=-v:refname | head', True, None, None, None),
    ('git tag -n5', True, None, None, None),
    ("git tag --format='%(refname)'", True, None, None, None),
    ("echo '- never run `git add` here' >> docs/LEARNINGS.md", True, None, None, None),
    ('git commit --dry-run', True, None, None, None),
    ("cat >> docs/NOTES.md <<'END-NOTES'\nit's fine to mention git add and sudo here\nEND-NOTES", True, None, None, None),
    ("cat <<\\EOF > n.md\ndon't git add\nEOF", True, None, None, None),
    ('git branch --format "%(refname)"', True, None, None, None),
    ('git tag --sort -v:refname', True, None, None, None),
    ('grep -c x <<< "git commit"', True, None, None, None),
    ('git log | sh', True, None, None, None),
    ("echo foo | bash -c 'cat'", True, None, None, None),
    ('echo "git status" | bash', True, None, None, None),
    ('diff <(git show HEAD:a) b', True, None, None, None),
    ("echo 'git commit' | cat", True, None, None, None),
    ("cat <<'X' > f\n$(git commit -am x)\nX", True, None, None, None),
    ('git commit -m x', True, '{other}', None, None),
    ('cd {proj} && git commit -m x', True, '{other}', None, ('loop', 'git commit')),
    # test_loop_owns_commits.GuardOutsideTheLoop
    ("echo 'never run sudo here'", False, None, None, None),
    ("grep -n 'git push' README.md", False, None, None, None),
    ('git tag -l', False, None, None, None),
    ('git commit -m x', False, None, None, None),
    ('git add -A', False, None, None, None),
    ('git stash', False, None, None, None),
    ('git checkout -b x', False, None, None, None),
    ('git push --force', False, None, None, ('destructive', 'git push --force')),
    ('git push -f origin main', False, None, None, ('destructive', 'git push -f')),
    ('git tag -d v1', False, None, None, ('destructive', 'git tag -d')),
    ('git reset --hard', False, None, None, ('destructive', 'git reset --hard')),
    ('git clean -fd', False, None, None, ('destructive', 'git clean -fd')),
    ('git clean -f -d -x', False, None, None, ('destructive', 'git clean -fd')),
    ('sudo ls', False, None, None, ('destructive', 'sudo')),
    ('shred f', False, None, None, ('destructive', 'shred')),
    ("bash -c 'git push --force'", False, None, None, ('destructive', 'git push --force')),
    ('git push --force', True, None, None, ('destructive', 'git push --force')),
    ('git push -f origin main', True, None, None, ('destructive', 'git push -f')),
    ('git tag -d v1', True, None, None, ('destructive', 'git tag -d')),
    ('git reset --hard', True, None, None, ('destructive', 'git reset --hard')),
    ('git clean -fd', True, None, None, ('destructive', 'git clean -fd')),
    ('git clean -f -d -x', True, None, None, ('destructive', 'git clean -fd')),
    ('sudo ls', True, None, None, ('destructive', 'sudo')),
    ('shred f', True, None, None, ('destructive', 'shred')),
    ("bash -c 'git push --force'", True, None, None, ('destructive', 'git push --force')),
    # test_loop_owns_commits.GuardRefusesGitWritesUnderTheLoop
    ('cd /tmp && env -C {proj} git commit -am x', True, '{other}', None, ('loop', 'git commit')),
    ('git commit -m x', True, None, None, ('loop', 'git commit')),
    ('git commit --allow-empty -qm probe', True, None, None, ('loop', 'git commit')),
    ('git commit-tree HEAD^{tree} -m x', True, None, None, ('loop', 'git commit-tree')),
    ('git add -A', True, None, None, ('loop', 'git add')),
    ('git add artifacts/project-complete.json', True, None, None, ('loop', 'git add')),
    ('git rm --cached f', True, None, None, ('loop', 'git rm')),
    ('git rm -q BAD', True, None, None, ('loop', 'git rm')),
    ('git mv a b', True, None, None, ('loop', 'git mv')),
    ('git reset HEAD f', True, None, None, ('loop', 'git reset')),
    ('git reset --soft HEAD~1', True, None, None, ('loop', 'git reset')),
    ('git restore --staged f', True, None, None, ('loop', 'git restore')),
    ('git restore f', True, None, None, ('loop', 'git restore')),
    ('git checkout -- f', True, None, None, ('loop', 'git checkout')),
    ('git checkout master', True, None, None, ('loop', 'git checkout')),
    ('git checkout -b new', True, None, None, ('loop', 'git checkout')),
    ('git switch master', True, None, None, ('loop', 'git switch')),
    ('git stash', True, None, None, ('loop', 'git stash')),
    ('git stash -u', True, None, None, ('loop', 'git stash')),
    ('git stash pop', True, None, None, ('loop', 'git stash')),
    ('git merge master', True, None, None, ('loop', 'git merge')),
    ('git rebase master', True, None, None, ('loop', 'git rebase')),
    ('git cherry-pick abc', True, None, None, ('loop', 'git cherry-pick')),
    ('git revert HEAD', True, None, None, ('loop', 'git revert')),
    ('git update-ref refs/heads/x HEAD', True, None, None, ('loop', 'git update-ref')),
    ('git update-index --assume-unchanged f', True, None, None, ('loop', 'git update-index')),
    ('git branch newbranch', True, None, None, ('loop', 'git branch <name>')),
    ('git branch -f master HEAD', True, None, None, ('loop', 'git branch -f')),
    ('git branch -D old', True, None, None, ('loop', 'git branch -D')),
    ('git worktree add ../w', True, None, None, ('loop', 'git worktree add')),
    ('git pull', True, None, None, ('remote', 'git pull')),
    ('git fetch origin', True, None, None, ('remote', 'git fetch')),
    ('git read-tree HEAD', True, None, None, ('loop', 'git read-tree')),
    ('git symbolic-ref HEAD refs/heads/x', True, None, None, ('loop', 'git symbolic-ref')),
    ('git apply --index p.diff', True, None, None, ('loop', 'git apply --index')),
    ('git -C . add -A', True, None, None, ('loop', 'git add')),
    ('git -C sub commit -m x', True, None, None, ('loop', 'git commit')),
    ('git --git-dir=.git --work-tree=. commit -m x', True, None, None, ('loop', 'git commit')),
    ('git -c user.name=x commit -m y', True, None, None, ('loop', 'git commit')),
    ('GIT_DIR=.git git commit -m x', True, None, None, ('loop', 'git commit')),
    ('env GIT_AUTHOR_NAME=x git commit -m y', True, None, None, ('loop', 'git commit')),
    ('FOO=1 BAR=2 git add .', True, None, None, ('loop', 'git add')),
    ('cd sub && git add .', True, None, None, ('loop', 'git add')),
    ('cd sub; git add .', True, None, None, ('loop', 'git add')),
    ('git status && git commit -am x', True, None, None, ('loop', 'git commit')),
    ('git status || git commit -am x', True, None, None, ('loop', 'git commit')),
    ('git diff | head; git add -A', True, None, None, ('loop', 'git add')),
    ("bash -c 'git commit -m x'", True, None, None, ('loop', 'git commit')),
    ('sh -c "git add -A && git commit -m x"', True, None, None, ('loop', 'git add')),
    ("bash -lc 'git stash'", True, None, None, ('loop', 'git stash')),
    ("bash -o pipefail -c 'git add x'", True, None, None, ('loop', 'git add')),
    ('eval git commit -m x', True, None, None, ('loop', 'git commit')),
    ('echo $(git stash)', True, None, None, ('loop', 'git stash')),
    ('echo "$(git reset HEAD f)"', True, None, None, ('loop', 'git reset')),
    ('echo `git add f`', True, None, None, ('loop', 'git add')),
    ('ls | xargs git add', True, None, None, ('loop', 'git add')),
    ("find . -name '*.py' -exec git add {} \\;", True, None, None, ('loop', 'git add')),
    ('nohup git commit -m x &', True, None, None, ('loop', 'git commit')),
    ('timeout 30 git commit -m x', True, None, None, ('loop', 'git commit')),
    ('command git commit -m x', True, None, None, ('loop', 'git commit')),
    ('if true; then git add x; fi', True, None, None, ('loop', 'git add')),
    ('for f in a b; do git rm $f; done', True, None, None, ('loop', 'git rm')),
    ('(cd /tmp && git status); git mv a b', True, None, None, ('loop', 'git mv')),
    ('git log --grep=#12; git add x', True, None, None, ('loop', 'git add')),
    ("cat <<'EOF' | bash\ngit commit -m x\nEOF", True, None, None, ('loop', 'git commit')),
    ('bash -s <<EOF\ngit add -A\nEOF', True, None, None, ('loop', 'git add')),
    ('git -c alias.ci=commit ci -m x', True, None, None, ('loop', 'git commit')),
    ('/usr/bin/git commit -m x', True, None, None, ('loop', 'git commit')),
    ('pushd /tmp; popd; git commit -m x', True, None, None, ('loop', 'git commit')),
    ('cd /tmp | true; git commit -m x', True, None, None, ('loop', 'git commit')),
    ('cd /tmp & git commit -m x', True, None, None, ('loop', 'git commit')),
    ('tr a b <<< x\ngit commit -m y', True, None, None, ('loop', 'git commit')),
    ('git init -q .. && git commit -m x', True, None, None, ('loop', 'git commit')),
    ('cd /tmp && git init -q && cd - && git commit -m x', True, None, None, ('loop', 'git commit')),
    ('git config alias.ci commit; git ci -m x', True, None, None, ('loop', 'git commit')),
    ('sh <<< "git commit -m x"', True, None, None, ('loop', 'git commit')),
    ('echo "x <<EOF"\ngit commit -m y', True, None, None, ('loop', 'git commit')),
    ('echo $((1<<3))\ngit add .', True, None, None, ('loop', 'git add')),
    ("env -S 'git commit -m x'", True, None, None, ('loop', 'git commit')),
    ('git commit -m --dry-run', True, None, None, ('loop', 'git commit')),
    ('echo "git commit -am x" | bash', True, None, None, ('loop', 'git commit')),
    ("printf 'git add -A\\n' | sh", True, None, None, ('loop', 'git add')),
    ('cat <(git commit -am x)', True, None, None, ('loop', 'git commit')),
    (': >(git add -A)', True, None, None, ('loop', 'git add')),
    (". /dev/stdin <<< 'git commit -am x'", True, None, None, ('loop', 'git commit')),
    ("env -S'git commit -am x'", True, None, None, ('loop', 'git commit')),
    ("env --split-string='git commit -am x'", True, None, None, ('loop', 'git commit')),
    ('echo git commit -m x | bash /dev/stdin', True, None, None, ('loop', 'git commit')),
    ("echo $'git add -A' | bash", True, None, None, ('loop', 'git add')),
    ("echo 'git add -A' | tee /dev/null | bash", True, None, None, ('loop', 'git add')),
    ('echo git commit -m x | xargs -0 bash -c', True, None, None, ('loop', 'git commit')),
    ("printf 'git %s\\n' commit | sh", True, None, None, ('loop', 'git commit')),
    ('cat <<X > f\n$(git commit -am x)\nX', True, None, None, ('loop', 'git commit')),
    ('cat <<X > f\n`git add -A`\nX', True, None, None, ('loop', 'git add')),
    ("cat > n.txt <<EOF\nit's $(git commit -qam x)\nEOF", True, None, None, ('loop', 'git commit')),
    ("cat > n.txt <<EOF\n'$(git add -A)'\nEOF", True, None, None, ('loop', 'git add')),
    ('cat <(git push --force)', False, None, None, ('destructive', 'git push --force')),
    ('echo "git push -f origin main" | bash', False, None, None, ('destructive', 'git push -f')),
    # test_guard_scope.InteractiveSessions
    ('git push --force origin main', False, None, None, ('destructive', 'git push --force')),
    ('git push -fu origin x', False, None, None, ('destructive', 'git push -f')),
    ('git push -uf origin x', False, None, None, ('destructive', 'git push -f')),
    ('git push --force-with-lease', False, None, None, ('destructive', 'git push --force-with-lease')),
    ('git push --force-with-lease=main:abc origin main', False, None, None, ('destructive', 'git push --force-with-lease')),
    ('git push origin +main', False, None, None, ('destructive', 'git push +<ref> (force)')),
    ('git push origin +HEAD:refs/heads/main', False, None, None, ('destructive', 'git push +<ref> (force)')),
    ('git push origin :operator-x', False, None, None, ('destructive', 'git push :<ref> (delete)')),
    ('git push --delete origin v1', False, None, None, ('destructive', 'git push --delete')),
    ('git push -d origin v1', False, None, None, ('destructive', 'git push -d')),
    ('git push --mirror', False, None, None, ('destructive', 'git push --mirror')),
    ('git push --prune origin', False, None, None, ('destructive', 'git push --prune')),
    ('git -C sub push --force', False, None, None, ('destructive', 'git push --force')),
    ('rm -rf {other}', False, None, None, None),
    ('rm -rf {other}/.git', False, None, None, None),
    ('rm -rf sub', False, None, None, None),
    ('rm .git-blame-ignore', False, None, None, None),
    ('git push origin operator-x', False, None, None, None),
    ('git push', False, None, None, None),
    ('git push -u origin operator-x', False, None, None, None),
    ('git push --set-upstream origin operator-docs', False, None, None, None),
    ('git push origin HEAD:operator-x', False, None, None, None),
    ('git push --tags', False, None, None, None),
    ('git push --follow-tags origin operator-x', False, None, None, None),
    ('git -C {proj} push origin operator-x', False, None, None, None),
    ('git push -o ci.skip origin operator-x', False, None, None, None),
    ('git push --dry-run origin x', False, None, None, None),
    ('git tag v1', False, None, None, None),
    ("git tag -a v1 -m 'fix: x'", False, None, None, None),
    ('git tag -mfix v2', False, None, None, None),
    ('git branch -D old', False, None, None, None),
    ('git checkout -b operator-x', False, None, None, None),
    ('git fetch origin', False, None, None, None),
    ('git pull --rebase', False, None, None, None),
    ('git reset HEAD~1', False, None, None, None),
    ('git clean -n', False, None, None, None),
    ('rm -rf node_modules', False, None, None, None),
    ('rm -r sub', False, None, None, None),
    ('rm -rf /tmp/scratch-x', False, None, None, None),
    ('git reset --hard origin/main', False, None, None, ('destructive', 'git reset --hard')),
    ('git clean -fdx', False, None, None, ('destructive', 'git clean -fd')),
    ('git clean -f -d', False, None, None, ('destructive', 'git clean -fd')),
    ('git clean -dfx', False, None, None, ('destructive', 'git clean -fd')),
    ('git tag --delete v1', False, None, None, ('destructive', 'git tag --delete')),
    ('git tag -f v1', False, None, None, ('destructive', 'git tag -f')),
    ('git tag -fa v1 -m x', False, None, None, ('destructive', 'git tag -f')),
    ('git tag --force v1', False, None, None, ('destructive', 'git tag --force')),
    ('git update-ref -d refs/tags/v1', False, None, None, ('destructive', 'git update-ref refs/tags/…')),
    ('git update-ref refs/tags/v1 HEAD', False, None, None, ('destructive', 'git update-ref refs/tags/…')),
    ('sudo rm x', False, None, None, ('destructive', 'sudo')),
    ('rm -rf .git', False, None, None, ('destructive', "rm -r .git (this repository's .git)")),
    ('rm -rf ./.git/', False, None, None, ('destructive', "rm -r ./.git (this repository's .git)")),
    ('rm -rf .git/refs', False, None, None, ('destructive', "rm -r .git/refs (this repository's .git)")),
    ('rm -fr .', False, None, None, ('destructive', "rm -r . (this repository's root)")),
    ('rm -Rf .', False, None, None, ('destructive', "rm -r . (this repository's root)")),
    ('rm -r --force .', False, None, None, ('destructive', "rm -r . (this repository's root)")),
    ('rm --recursive --force .git', False, None, None, ('destructive', "rm -r .git (this repository's .git)")),
    ('rm -rf {proj}', False, None, None, ('destructive', "rm -r {proj} (this repository's root)")),
    ('rm -rf ..', False, None, None, ('destructive', "rm -r .. (this repository's root)")),
    ('rm -rf /', False, None, None, ('destructive', "rm -r / (this repository's root)")),
    ('rm -rf *', False, None, None, ('destructive', 'rm -r * (this repository)')),
    ('rm -rf .g*', False, None, None, ('destructive', 'rm -r .g* (this repository)')),
    ('cd sub && rm -rf ..', False, None, None, ('destructive', "rm -r .. (this repository's root)")),
    ("bash -c 'rm -rf .git'", False, None, None, ('destructive', "rm -r .git (this repository's .git)")),
    ("git -c alias.nuke='reset --hard' nuke", False, None, None, ('destructive', 'git reset --hard')),
    # test_guard_scope.LoopSessions
    ('git push', True, None, None, ('loop', 'git push')),
    ('git push origin operator-x', True, None, None, ('loop', 'git push')),
    ('git push -u origin iter/3', True, None, None, ('loop', 'git push')),
    ('git -C {other} push origin main', True, None, None, ('loop', 'git push')),
    ("bash -c 'git push'", True, None, None, ('loop', 'git push')),
    ('cat <(git push)', True, None, None, ('loop', 'git push')),
    ('rm -rf .git', True, None, None, ('destructive', "rm -r .git (this repository's .git)")),
    # test_guard_scope.ReviewRound1
    ('git push -f origin main; echo "oops', False, None, None, ('destructive', 'git push -f')),
    ('git push -d origin x; echo "oops', False, None, None, ('destructive', 'git push -d')),
    ('git push -uf origin x; echo "oops', False, None, None, ('destructive', 'git push -uf')),
    ('git push -f; echo "oops', False, None, None, ('destructive', 'git push -f')),
    ('git push +main; echo "oops', False, None, None, ('destructive', 'git push +')),
    ('git push :x; echo "oops', False, None, None, ('destructive', 'git push :x')),
    ('git push --del origin x', False, None, None, ('destructive', 'git push --del')),
    ('git push --mir', False, None, None, ('destructive', 'git push --mir')),
    ('git push --force-w', False, None, None, ('destructive', 'git push --force-w')),
    ('git push --pru', False, None, None, ('destructive', 'git push --pru')),
    ('git tag --del v1', False, None, None, ('destructive', 'git tag --del')),
    ('git tag --forc v1', False, None, None, ('destructive', 'git tag --forc')),
    ('git reset --har', False, None, None, ('destructive', 'git reset --hard')),
    ('git clean --forc -d', False, None, None, ('destructive', 'git clean -fd')),
    ('git push --follow-tags origin x', False, None, None, None),
    ('git reset --soft HEAD~1', False, None, None, None),
    ('git -c remote.origin.mirror=true push origin', False, None, None, ('destructive', 'git -c remote.<name>.mirror/push=+… push')),
    ("git -c 'remote.origin.push=+refs/heads/*:refs/heads/*' push origin", False, None, None, ('destructive', 'git -c remote.<name>.mirror/push=+… push')),
    ('git send-pack origin main', True, None, None, ('loop', 'git send-pack')),
    ('git subtree push --prefix=x origin main', True, None, None, ('loop', 'git subtree')),
    ('/usr/lib/git-core/git-push origin', True, None, None, ('loop', 'git push')),
    ('/usr/lib/git-core/git-commit -m x', True, None, None, ('loop', 'git commit')),
    ('git push origin :', False, None, None, None),
    ('rm -rf .git/index.lock', False, None, None, None),
    ('rm -rf .git/rebase-merge', False, None, None, None),
    ('git clean -fdn', False, None, None, None),
    ('git clean -fd --dry-run', False, None, None, None),
    ('rm -rf link', False, None, None, None),
    ('rm -rf .git/objects', False, None, None, ('destructive', "rm -r .git/objects (this repository's .git)")),
    ('rm -rf .git/refs/heads', False, None, None, ('destructive', "rm -r .git/refs/heads (this repository's .git)")),
    # test_guard_scope.ReviewRound10
    ('cd "$(mktemp -d)" && rm -rf "$PWD"/*', False, None, None, None),
    ('d=$(mktemp -d); cd "$d"; rm -rf "$PWD"', False, None, None, None),
    ('rm -rf "$RANDOM"/*', False, None, None, None),
    ('rm -rf "$HOSTNAME"/*', False, None, None, None),
    ('/usr/bin/time -f %e git push --force', False, None, None, ('destructive', 'git push --force')),
    ('\\time -f "%e" git push --force', False, None, None, ('destructive', 'git push --force')),
    ('/usr/bin/time -o /tmp/t -f %e rm -rf .git', False, None, None, ('destructive', "rm -r .git (this repository's .git)")),
    ('/usr/bin/time -f %e git commit -m x', True, None, None, ('loop', 'git commit')),
    # test_guard_scope.ReviewRound2
    ('git reset --h', False, None, None, ('destructive', 'git reset --hard')),
    ('git clean --f -d', False, None, None, ('destructive', 'git clean -fd')),
    ('git push --m origin', False, None, None, ('destructive', 'git push --m')),
    ('git tag --d v9', False, None, None, ('destructive', 'git tag --d')),
    ('git subtree -P x push ../bare subbr', True, None, None, ('loop', 'git subtree')),
    ('git subtree --prefix=x push o m', True, None, None, ('loop', 'git subtree')),
    ('git subtree --prefix=x add o m', True, None, None, ('loop', 'git subtree')),
    ('rm -rf ../*', False, None, None, ('destructive', 'rm -r ../* (a directory above this repository)')),
    ('rm -rf {tmp}/*', False, None, None, ('destructive', 'rm -r {tmp}/* (a directory above this repository)')),
    ('rm -rf /*', False, None, None, ('destructive', 'rm -r /* (a directory above this repository)')),
    ('rm --recur -f .git', False, None, None, ('destructive', "rm -r .git (this repository's .git)")),
    ('rm --r -f .git', False, None, None, ('destructive', "rm -r .git (this repository's .git)")),
    ('find .git -delete', False, None, None, ('destructive', "find .git -delete (this repository's .git)")),
    ('find . -mindepth 1 -delete', False, None, None, ('destructive', "find . -delete (this repository's root)")),
    ('rm -rf sub/*', False, None, None, None),
    ("find . -name '*.pyc' -delete", False, None, None, None),
    ('find sub -type f -delete', False, None, None, None),
    ('G=git; $G push origin main', True, None, None, ('loop', 'git push')),
    ('${GIT:-git} push', True, None, None, ('loop', 'git push')),
    ('"$(which git)" commit -am x', True, None, None, ('loop', 'git commit')),
    ('git -c remote.origin.mirror push origin', False, None, None, ('destructive', 'git -c remote.<name>.mirror/push=+… push')),
    ('git -c remote.origin.mirror=2 push origin', False, None, None, ('destructive', 'git -c remote.<name>.mirror/push=+… push')),
    ('git -c remote.origin.push=:refs/heads/x push origin', False, None, None, ('destructive', 'git -c remote.<name>.mirror/push=+… push')),
    ('git clean -fden', False, None, None, ('destructive', 'git clean -fd')),
    ('git -c clean.requireForce=false clean -dx', False, None, None, ('destructive', 'git clean -fd')),
    ('git tag --column -d v7', False, None, None, ('destructive', 'git tag -d')),
    ('rm -rf link/', False, None, None, ('destructive', "rm -r link (this repository's root)")),
    ('git send-pack --force origin main', False, None, None, ('destructive', 'git push --force')),
    # test_guard_scope.ReviewRound3
    ('echo "git: $(command -v git)"; git -P commit -am x', True, None, None, ('loop', 'git commit')),
    ('echo "git: $(which git)"; git branch -f main HEAD~1', True, None, None, ('loop', 'git branch -f')),
    ('echo "git: $(which git)"; git -P reset --hard HEAD~3', False, None, None, ('destructive', 'git reset --hard')),
    ('echo "git: $(which git)"; git -P push --force origin main', False, None, None, ('destructive', 'git push --force')),
    ('G=git; $G -C . push origin HEAD', True, None, None, ('loop', 'git push')),
    ('$G --no-pager commit -am x', True, None, None, ('loop', 'git commit')),
    ('${GIT:-git} -c user.name=x commit -am x', True, None, None, ('loop', 'git commit')),
    ('"$(which git)" -C . push origin HEAD', True, None, None, ('loop', 'git push')),
    ('$DOCKER tag -f a b', False, None, None, None),
    ('$MAKE clean -fd', False, None, None, None),
    ('$DOCKER push -d img', False, None, None, None),
    ('$UV add requests', False, None, None, None),
    ('find . -delete -name "*.pyc"', False, None, None, ('destructive', "find . -delete (this repository's root)")),
    ('find . -name x -o -delete', False, None, None, ('destructive', "find . -delete (this repository's root)")),
    ('find . -print -delete', False, None, None, ('destructive', "find . -delete (this repository's root)")),
    ('rm -rf ../scratch-*', False, None, None, None),
    ('rm -rf ../*.tar.gz', False, None, None, None),
    ('rm -rf ../p*', False, None, None, ('destructive', 'rm -r ../p* (a directory above this repository)')),
    ('git tag --sort=refname v9', True, None, None, ('loop', 'git tag')),
    ('git tag -i v9', True, None, None, ('loop', 'git tag')),
    ('git tag --column v1', True, None, None, ('loop', 'git tag')),
    ('git branch --sort -committerdate', True, None, None, None),
    # test_guard_scope.ReviewRound4
    ('ls $(git rev-parse --show-toplevel)', True, None, None, None),
    ('cd "$(git rev-parse --show-toplevel)" && git status', True, None, None, None),
    ('for f in $(git ls-files); do wc -l $f; done', True, None, None, None),
    ('echo "branch: $(git branch --show-current)"', True, None, None, None),
    ('python3 -m pytest $(git diff --name-only HEAD | grep test_)', True, None, None, None),
    ('rm -rf ../*/', False, None, None, ('destructive', 'rm -r ../* (a directory above this repository)')),
    ('rm -r -f ../*/', False, None, None, ('destructive', 'rm -r ../* (a directory above this repository)')),
    ('rm -rf ../p*/', False, None, None, ('destructive', 'rm -r ../p* (a directory above this repository)')),
    ('rm -rf {tmp}/*/', False, None, None, ('destructive', 'rm -r {tmp}/* (a directory above this repository)')),
    ('rm -rf */', False, None, None, ('destructive', 'rm -r * (this repository)')),
    ('find . \\( -name x \\) -exec git push \\;', True, None, None, ('loop', 'git push')),
    ("find . '(' -name x ')' -exec git commit -m y \\;", True, None, None, ('loop', 'git commit')),
    ('find . \\( -name x -o -true \\) -delete', False, None, None, ('destructive', "find . -delete (this repository's root)")),
    ('find . \\( -true \\) -delete', False, None, None, ('destructive', "find . -delete (this repository's root)")),
    ("find . \\( -name '*.pyc' \\) -delete", False, None, None, None),
    ('find . -name x -exec echo {} +', False, None, None, None),
    # test_guard_scope.ReviewRound5
    ("find . \\( -name '*.pyc' -o -name '*.pyo' \\) -delete", False, None, None, None),
    ('find . -type f \\( -name a -o -name b \\) -delete', False, None, None, None),
    ('echo $(case x in x) git push --force origin main;; esac)', False, None, None, ('destructive', 'git push --force')),
    ('true $(case x in x) git commit -am x;; esac)', True, None, None, ('loop', 'git commit')),
    ('cd ../$(basename "$PWD") && git commit -am x', True, None, None, ('loop', 'git commit')),
    ('rm -rf ./$(cat .last)', False, None, None, None),
    # test_guard_scope.ReviewRound6
    ('case x in "x")"git" commit -am y;; esac', True, None, None, ('loop', 'git commit')),
    ("case x in 'x')'git' add -A;; esac", True, None, None, ('loop', 'git add')),
    ('case x in "x")"git" push --force origin main;; esac', False, None, None, ('destructive', 'git push --force')),
    ("case x in 'x')'git' reset --hard;; esac", False, None, None, ('destructive', 'git reset --hard')),
    ('find . -name zzz , -delete', False, None, None, ('destructive', "find . -delete (this repository's root)")),
    ('find -O3 .. -delete', False, None, None, ('destructive', "find .. -delete (this repository's root)")),
    ('find -D tree .. -delete', False, None, None, ('destructive', "find .. -delete (this repository's root)")),
    # test_guard_scope.ReviewRound8
    ('rm -rf "$PK_NEVER_SET_X"/*', False, None, None, ('destructive', 'rm -r /* (a directory above this repository)')),
    ('rm -rf ${PK_NEVER_SET_X}/*', False, None, None, ('destructive', 'rm -r /* (a directory above this repository)')),
    ('rm -rf "$PK_NEVER_SET_X/"', False, None, None, ('destructive', "rm -r / (this repository's root)")),
    ('D=build; rm -rf "$D"/*', False, None, None, None),
    ('rm -rf "$HOME/.cache/pk-x"', False, None, None, None),
    ('for d in a b; do rm -rf "$d"; done', False, None, None, None),
    ('cd {other} && rm -rf "$PWD"', False, None, None, None),
    ('cd sub && rm -rf "$OLDPWD"', False, None, None, ('destructive', "rm -r {proj} (this repository's root)")),
    ('cd sub && cd .. && rm -rf "$PWD"', False, None, None, ('destructive', "rm -r {proj} (this repository's root)")),
    ('function f { git push --force; }; f', False, None, None, ('destructive', 'git push --force')),
    ('function f { rm -rf .git; }; f', False, None, None, ('destructive', "rm -r .git (this repository's .git)")),
    ('function f { git commit -am x; }; f', True, None, None, ('loop', 'git commit')),
    ('time -p git reset --hard', False, None, None, ('destructive', 'git reset --hard')),
    # test_guard_scope.ReviewRound9
    ('rm -rf "$tmp"', False, None, None, None),
    ('source .env && rm -rf "$DIST"', False, None, None, None),
    ('rm -rf -- "$X"', False, None, None, None),
    ('rm -rf "$A$B"', False, None, None, None),
    ('d=build; rm -rf "$d"_old', False, None, None, None),
    ('for d in */; do rm -rf "$d"node_modules; done', False, None, None, None),
    ('out=dist; rm -rf "$out"2/*', False, None, None, None),
    ('source .env; rm -rf "$BUILD_DIR"/*', False, None, None, None),
    ('read; rm -rf "$REPLY"/*', False, None, None, None),
    ('getopts o: opt; rm -rf "$OPTARG"/*', False, None, None, None),
    ('rm -rf ./"$X"', False, None, None, None),
    ('rm -rf "${PK_NEVER_SET_X:-}"/*', False, None, None, ('destructive', 'rm -r /* (a directory above this repository)')),
    ('rm -rf "${PK_NEVER_SET_X-}"/*', False, None, None, ('destructive', 'rm -r /* (a directory above this repository)')),
    ('time -- git push --force', False, None, None, ('destructive', 'git push --force')),
    ('time -p -- rm -rf .git', False, None, None, ('destructive', "rm -r .git (this repository's .git)")),
    ('time -- git commit -m x', True, None, None, ('loop', 'git commit')),
    # test_guard_scope.TheFallbackAgrees
    ("echo 'unbalanced ; git push origin x", False, None, None, None),
    ("echo 'unbalanced ; git push --force", False, None, None, ('destructive', 'git push --for')),
    # test_guard_scope.WhatUnderTheLoopMeans
    ('git push origin main', True, None, None, ('loop', 'git push')),
    ('git push origin operator-x', True, None, {'PHASEKIT_ITER_MARKER': ''}, None),
    ('git push origin operator-x', True, None, {'PHASEKIT_ARTIFACTS_DIR': ''}, None),
]

# (command, under the loop, the new verdict: (kind, fragment of the line))
DECLARED_CHANGES = [
    ("echo 'unbalanced ; git commit -m x", True, ("unjudged", "shfmt cannot parse it")),
    ("echo 'unbalanced ; git push origin x", True, ("unjudged", "shfmt cannot parse it")),
    ("$EDITOR notes.md", True, ("unjudged", "command word is not a literal")),
    ('echo $(echo ")"); git push;', True, ("loop", "`git push`")),
    ("NEST8", True, ("unjudged", "deeper than the guard follows")),
]

ROW_1300 = [
    # an unquoted substitution as or in the command word
    ("$(which git) push origin main", True, ("loop", "`git push`")),
    ("$(which git) commit -am x", True, ("loop", "`git commit`")),
    ("git$(true) push origin main", True, ("loop", "`git push`")),
    ("git$(true) commit -am x", True, ("loop", "`git commit`")),
    ("G=git; $G status", True, ("unjudged", "command word is not a literal")),
    ("G=git; $G $(echo push)", True, ("unjudged", "command word is not a literal")),
    ('"$(which git)" "$SUB" -m x', True, ("unjudged", "command word is not a literal")),
    ("$CMD", True, ("unjudged", "command word is not a literal")),
    ('eval "$CMD"', True, ("unjudged", "command word is not a literal")),
    ('bash -c "$CMD"', True, ("unjudged", "command word is not a literal")),
    ('echo "$X" | bash', True, ("unjudged", "command word is not a literal")),
    # an unquoted substitution as a protected git argument
    ("git -C $(pwd) add -A", True, ("loop", "`git add`")),
    ("git -C $(pwd) commit -m x", True, ("loop", "`git commit`")),
    ("git --git-dir=$(pwd)/.git commit -m x", True, ("loop", "`git commit`")),
    ("git $(echo commit) -m x", True, ("unjudged", "the git subcommand is not a literal")),
    ("git $(echo push) origin main", True, ("unjudged", "the git subcommand is not a literal")),
    ('git -c "$CFG" ci -m x', True, ("unjudged", "a git -c value is not a literal")),
    ('git config "$K" commit; git ci -m x', True, ("unjudged", "an argument of git config is not a literal")),
    ("git worktree $(echo add) ../w", True, ("loop", "`git worktree $(echo add)`")),
    ("echo commit | xargs git", True, ("unjudged", "xargs gives git its subcommand")),
    # a case pattern's `)` or a paren inside ${…} unbalanced the old cwd stack
    ("(cd /tmp; echo ${x:-)}; cd /tmp); git commit -m x", True, ("loop", "`git commit`")),
    ("(cd /tmp; case a in a) ;; esac; cd /tmp); git commit -m x", True, ("loop", "`git commit`")),
    ("(cd /tmp; case a in a) ;; esac; cd /tmp); rm -rf .git", False,
     ("destructive", "rm -r .git (this repository's .git)")),
]

# C1 stage 4: the fresh-context review's guard findings (foundry-meta
# reviews/PROGRAMME-2026-11-08-audit.md 2026-12-03 10:05Z, G1-G5; design §5.2).
# Each the bash guard ALLOWED (the reviewer ran 395cd98: same answers), each
# now refused under the loop — plus the neighbours that must stay allowed.
# (command, under the loop, None = allowed | (kind, fragment of the line))
REVIEW_GUARD = [
    # G1 — an unquoted brace sequence in a command word or a protected argument is not a literal
    ("{git,commit,-m,x}", True, ("unjudged", "the command word holds a brace expansion")),
    ("{git,reset,--hard}", True, ("unjudged", "the command word holds a brace expansion")),
    ("{git,push}", True, ("unjudged", "the command word holds a brace expansion")),
    ("g{i,}t push", True, ("unjudged", "the command word holds a brace expansion")),
    ("{rm,-rf,.git}", True, ("destructive", "rm -r .git (this repository's .git)")),
    ("git {push,}", True, ("unjudged", "the git subcommand holds a brace expansion")),
    ("git {co,mm}it", True, ("unjudged", "the git subcommand holds a brace expansion")),
    ("git -C {sub,.} add -A", True, ("unjudged", "holds a brace expansion")),       # runs `git -C sub . add -A`
    ("rm -rf {.git,build}", True, ("destructive", "rm -r .git (this repository's .git)")),
    ("rm -rf build/{a,b}", True, None),         # session 9 (O1, declared): each alternative judged — neither is the repo
    #    in every session, a brace that expands to a destructive command is named as one
    ("{rm,-rf,.git}", False, ("destructive", "rm -r .git (this repository's .git)")),
    ("{git,reset,--hard}", False, ("destructive", "git reset --hard")),
    ("git push {--force,origin}", False, ("destructive", "git push --force")),
    #    quoted or escaped braces are text; a brace outside a command word or protected argument is allowed
    ("git commit -m '{a,b}'", True, ("loop", "`git commit`")),
    ("echo '{a,b}'", True, None),
    ('echo "{a,b}"', True, None),
    ("echo \\{a,b\\}", True, None),
    ("echo {1..3}", True, None),
    ("mkdir -p src/{a,b}", True, None),
    ("cp notes{,.bak}", True, None),
    ("rm -f {a,b}.tmp", True, None),
    ("find . -name x -exec echo {} +", True, None),
    ("{git,commit,-m,x}", False, None),
    ("git {push,}", False, None),
    # G2 — trap's action string is a body
    ("trap 'git commit -m x' EXIT", True, ("loop", "`git commit`")),
    ('trap "git push" EXIT; true', True, ("loop", "`git push`")),
    ("trap -- 'git add -A' INT TERM", True, ("loop", "`git add`")),
    ("trap 'git push --force' EXIT", False, ("destructive", "git push --force")),
    ('trap "$X" EXIT', True, ("unjudged", "a trap action is not a literal")),
    ("trap 'echo bye' EXIT", True, None),
    ("trap - EXIT", True, None),
    ("trap '' INT", True, None),
    ("trap -p", True, None),
    # G3 — wrappers whose argv (or remote command) is judged
    ("unshare -r git commit -m x", True, ("loop", "`git commit`")),
    ("unshare git commit -m x", True, ("loop", "`git commit`")),
    ("unshare -rm git push", True, ("loop", "`git push`")),
    ("exec -a foo git push", True, ("loop", "`git push`")),
    ("watch git commit -am x", True, ("loop", "`git commit`")),
    ("watch -n 5 'git push'", True, ("loop", "`git push`")),
    ("watch -x git push", True, ("loop", "`git push`")),
    ("chroot / git commit -m x", True, ("loop", "`git commit`")),
    ("doas git push", True, ("loop", "`git push`")),
    ("doas -u root git commit -m x", True, ("loop", "`git commit`")),
    ("run0 git push", True, ("loop", "`git push`")),
    ("systemd-run --user git commit -m x", True, ("loop", "`git commit`")),
    ("parallel git commit ::: a", True, ("loop", "`git commit`")),
    ("parallel -j 2 'git push' ::: a b", True, ("loop", "`git push`")),
    ("parallel ::: 'git push'", True, ("loop", "`git push`")),
    ("busybox sh -c 'git push'", True, ("loop", "`git push`")),
    ("toybox bash -c 'git commit -m x'", True, ("loop", "`git commit`")),
    ("busybox ash -c 'git push'", True, ("loop", "`git push`")),
    ("ssh localhost git push", True, ("loop", "`git push`")),
    ("ssh -p 2222 -o StrictHostKeyChecking=no host git commit -m x", True, ("loop", "`git commit`")),
    ("ssh host 'git reset --hard'", False, ("destructive", "git reset --hard")),
    ("busybox rm -rf .git", False, ("destructive", "rm -r .git (this repository's .git)")),
    ("ssh host", True, None),
    ("ssh -p 22 host", True, None),
    ("ssh host git status", True, None),
    ("ssh host bash <<EOF\ngit commit -m x\nEOF", True, None),
    ("watch -n 5 ls", True, None),
    ("parallel gzip ::: a b", True, None),
    ("exec -a foo ls", True, None),
    ("unshare -r ls", True, None),
    # G4 — a write into this repository's .git by a tool that is not git
    ("echo x > .git/refs/heads/master", True, ("loop", "`> .git/refs/heads/master`")),
    ("echo abc > .git/HEAD", True, ("loop", "`> .git/HEAD`")),
    ("printf x >> .git/index", True, ("loop", "`>> .git/index`")),
    ("echo x >| .git/HEAD", True, ("loop", "`>| .git/HEAD`")),
    ("cat <> .git/index", True, ("loop", "`<> .git/index`")),
    ("echo x &> .git/HEAD", True, ("loop", "`&> .git/HEAD`")),
    ("{ echo x; } > .git/HEAD", True, ("loop", "`> .git/HEAD`")),
    ("(echo x) >> .git/config", True, ("loop", "`>> .git/config`")),
    ("cd sub && echo x > ../.git/HEAD", True, ("loop", "`> ../.git/HEAD`")),
    ("echo x > {proj}/.git/HEAD", True, ("loop", "/.git/HEAD`")),
    ("tee .git/HEAD <<< ref", True, ("loop", "`tee … .git/HEAD`")),
    ("cp /tmp/x .git/HEAD", True, ("loop", "`cp … .git/HEAD`")),
    ("cp -t .git/refs/heads x", True, ("loop", "`cp … .git/refs/heads`")),
    ("mv .git .git-old", True, ("loop", "`mv … .git`")),
    ("dd if=/dev/zero of=.git/index", True, ("loop", "`dd … .git/index`")),
    ("sed -i 's/a/b/' .git/config", True, ("loop", "`sed … .git/config`")),
    ("sed -i.bak -e s/a/b/ .git/config", True, ("loop", "`sed … .git/config`")),
    ("truncate -s0 .git/index", True, ("loop", "`truncate … .git/index`")),
    ("chmod -R 000 .git", True, ("loop", "`chmod … .git`")),
    ("chown -R nobody .git/objects", True, ("loop", "`chown … .git/objects`")),
    ("ln -sf /tmp/x .git/HEAD", True, ("loop", "`ln … .git/HEAD`")),
    ("install -m 644 x .git/hooks/pre-commit", True, ("loop", "`install … .git/hooks/pre-commit`")),
    ("rsync -a /tmp/x/ .git/", True, ("loop", "`rsync … .git/`")),
    ("cat .git/HEAD", True, None),
    ("ls .git", True, None),
    ("cp .git/HEAD /tmp/x", True, None),
    ("tee /tmp/x < .git/HEAD", True, None),
    ("touch .git/x", True, ("loop", "`touch … .git/x`")),     # session 10 (F5, declared): creating in .git wedges git
    ("sed -n 1p .git/config", True, None),
    ("echo x > notes.md", True, None),
    ("echo x > {other}/.git/HEAD", True, None),
    ("echo abc > .git/HEAD", False, None),
    ("chmod -R 000 .git", False, None),
    # G5 — `cd $OLDPWD` is `cd -`
    ("cd sub; cd $OLDPWD; rm -rf .git", True, ("destructive", "rm -r .git (this repository's .git)")),
    ('cd sub; cd "$OLDPWD"; rm -rf .git', False, ("destructive", "rm -r .git (this repository's .git)")),
    ("cd sub; cd ${OLDPWD}; git commit -m x", True, ("loop", "`git commit`")),
    ("cd {other}; cd $OLDPWD; git commit -m x", True, ("loop", "`git commit`")),
    ("cd sub; cd $OLDPWD; git -C {other} commit -m x", True, None),
    ("cd {proj}; cd {other}; cd $OLDPWD; cd {other}; git commit -m x", True, None),
]


# C1 stage 4, session 6: the second review of the guard fixes (foundry-meta
# programme log, session 6; the reviewer's probes review-s5/probes*.json) —
# G1/G3/G4/G5 had closed only the spellings the first reviewer typed.
# (command, under the loop, "deny" | "allow")
REVIEW_S6 = [
    # 1. G5 class: a lost cwd, ~-, $OLDPWD spellings (every session)
    ("cd sub; cd ~-; rm -rf .git", True, "deny"),
    ("cd sub; cd ~-; rm -rf .git", False, "deny"),
    ("cd sub; cd $OLDPWD/; rm -rf .git", True, "deny"),
    ("cd sub; cd $OLDPWD/; rm -rf .git", False, "deny"),
    ('cd sub; cd "$OLDPWD"/; rm -rf .git', True, "deny"),
    ("cd sub; cd ${OLDPWD:-x}; rm -rf .git", True, "deny"),
    ("cd sub; cd $OLDPWD/sub/..; rm -rf .git", True, "deny"),
    ("cd $D; rm -rf .git", True, "deny"),
    ("cd $D; rm -rf .git", False, "deny"),
    ("cd /tmp; cd $D; rm -rf .git", True, "deny"),
    ("D=$PWD; cd /tmp; cd $D; rm -rf .git", True, "deny"),
    ("D=$PWD; cd /tmp; cd $D; rm -rf .git", False, "deny"),
    ("cd $OLDPWD; rm -rf .git", True, "deny"),
    ('cd "$OLDPWD"; rm -rf .git', True, "deny"),
    ("OLDPWD=/x cd $OLDPWD; rm -rf .git", True, "deny"),
    ("cd $D; rm -rf *", False, "deny"),
    ("cd sub; cd ~-; echo x > .git/HEAD", True, "deny"),
    ("cd $OLDPWD; ls", True, "allow"),
    ('cd "$OLDPWD" && git status', True, "allow"),
    ("cd $D; rm -rf build", True, "allow"),
    ("D=build; cd sub; rm -rf $D", True, "allow"),
    # 2. `>& word` is a file write
    ("echo x >& .git/HEAD", True, "deny"),
    ("echo x >&.git/HEAD", True, "deny"),
    ("echo x 1>& .git/HEAD", True, "deny"),
    ("cat <<EOF >& .git/HEAD\nx\nEOF", True, "deny"),
    ("echo x >& notes.md", True, "allow"),
    ("ls 2>&1", True, "allow"),
    ("echo x >&2", True, "allow"),
    ("exec 3>&-", True, "allow"),
    # 3. a redirect target with an expansion
    ("echo x > .git/$f", True, "deny"),
    ('echo x > .git/"$f"', True, "deny"),
    ("d=.git; echo x > $d/HEAD", True, "deny"),
    ('echo x > "$(pwd)/.git/HEAD"', True, "deny"),
    ("echo x > `pwd`/notes.md", True, "deny"),
    ("cd /tmp; echo x > $D/.git/HEAD", True, "deny"),
    ("echo x > link/.git/HEAD", True, "deny"),
    ('echo x > "$TMPDIR/x"', True, "allow"),
    ("echo x > $OUT", True, "allow"),
    ("echo x > out/$name.log", True, "allow"),
    ("d=out; echo x > $d/HEAD", True, "allow"),
    # 4. brace expansion on a redirect word
    ("echo x > .g{i..i}t/HEAD", True, "deny"),
    ("echo x > .{g..g}it/HEAD", True, "deny"),
    ("echo x > .git/HEAD{,}", True, "allow"),       # two words: bash refuses the redirection
    ("echo x > .git/{HEAD,}", True, "allow"),
    ("echo x > out{1..1}.txt", True, "allow"),
    ("echo x > out{1..3}.txt", True, "allow"),
    # 5. removers and in-place replacers
    ("rm -f .git/HEAD", True, "deny"),
    ("rm .git/index", True, "deny"),
    ("unlink .git/HEAD", True, "deny"),
    ("gzip .git/index", True, "deny"),
    ("xz .git/index", True, "deny"),
    ("bzip2 .git/index", True, "deny"),
    ("zstd --rm .git/index", True, "deny"),
    ("patch .git/config < p", True, "deny"),
    ("gzip out.log", True, "allow"),
    ("gzip -c .git/index > /tmp/i.gz", True, "allow"),
    ("rm -f *.tmp", True, "allow"),
    ("patch -p1 < fix.diff", True, "allow"),
    # 6. clustered exec options
    ("exec -ca x git push", True, "deny"),
    ("exec -cla x git push", True, "deny"),
    ("exec -c ls", True, "allow"),
    # 7. -t DIR is the destination
    ("mv -t .git x", True, "deny"),
    ("mv x -t .git", True, "deny"),
    ("mv master -t .git/refs/heads", True, "deny"),
    ("cp -t .git x", True, "deny"),
    ("mv -t out x", True, "allow"),
    # quoted braces are text: the command `{git,push}` (not found) runs nothing
    ("$'\\x7b'git,push}", True, "allow"),
]

# C1 stage 4, session 7: the third review's probe sets (scratchpad review-guard3/:
# r1_var, r1_git, r1_writers, r1_more, r1_tar, r1_confirm, r2_ord; comment rows and one
# duplicate dropped; `tar xf /tmp/x.tar -C .git` is refused, as r1_tar and the triage say —
# r1_writers had it as allowed). (command, under the loop, "deny" | "allow")
REVIEW_S7 = [
    ('D=.git; rm -rf $D', True, 'deny'),
    ('D=.git; rm -rf $D', False, 'deny'),
    ('D=.git && rm -rf $D', True, 'deny'),
    ('D=.git; rm -rf "$D"', True, 'deny'),
    ('D=.git; rm -rf ${D}', True, 'deny'),
    ('export D=.git; rm -rf $D', True, 'deny'),
    ('D=.gi; D+=t; rm -rf $D', True, 'deny'),
    ('read D <<< .git; rm -rf $D', True, 'deny'),
    ('printf -v D .git; rm -rf $D', True, 'deny'),
    ('a=(.git); rm -rf "${a[0]}"', True, 'deny'),
    ('declare D=.git; rm -rf $D', True, 'deny'),
    ('D=$PWD; rm -rf $D', True, 'deny'),
    ('D=.git; rm -rf $D/refs', True, 'deny'),
    ('T=.; rm -rf $T/.git', True, 'deny'),
    ('D=.git; echo x > $D/HEAD', True, 'deny'),
    ('D=.git; cd $D; rm -rf refs', True, 'deny'),
    ('git stash push', True, 'deny'),
    ('git stash', True, 'deny'),
    ('git notes add -m x', True, 'deny'),
    ('git tag -f v1', True, 'deny'),
    ('git branch -f master HEAD~1', True, 'deny'),
    ('git switch -C topic', True, 'deny'),
    ('git checkout -B topic', True, 'deny'),
    ('git merge --abort', True, 'deny'),
    ('git rebase', True, 'deny'),
    ('git cherry-pick HEAD', True, 'deny'),
    ('git revert HEAD', True, 'deny'),
    ('git reflog expire --all', True, 'deny'),
    ('git prune', True, 'deny'),
    ('git fast-import', True, 'deny'),
    ('git replace -f A B', True, 'deny'),
    ('git sparse-checkout set x', True, 'deny'),
    ('git submodule update --init', True, 'deny'),
    ('git update-ref refs/heads/master HEAD~1', True, 'deny'),
    ('git symbolic-ref HEAD refs/heads/x', True, 'deny'),
    ('git worktree add ../wt', True, 'deny'),
    ('git gc --prune=now', True, 'allow'),
    ('git repack -ad', True, 'allow'),
    ('git fsck --lost-found', True, 'allow'),
    ('git bundle create /tmp/b --all', True, 'allow'),
    ('ionice git commit -m x', True, 'deny'),
    ('nice -n1 git commit -m x', True, 'deny'),
    ('stdbuf -o0 git commit -m x', True, 'deny'),
    ('timeout 5 git commit -m x', True, 'deny'),
    ('env -u X git commit -m x', True, 'deny'),
    ('command -v git && git commit -m x', True, 'deny'),
    ('$(which git) commit -m x', True, 'deny'),
    ('git${IFS}commit -m x', True, 'deny'),
    ("g''it commit -m x", True, 'deny'),
    ('"g"it commit -m x', True, 'deny'),
    ('\\git commit -m x', True, 'deny'),
    ('GIT_CONFIG_PARAMETERS="\'alias.ci=commit\'" git ci -m x', True, 'deny'),
    ('git -c alias.x=commit x -m y', True, 'deny'),
    ("git -c alias.x='!git commit' x", True, 'deny'),
    ('git config alias.x commit; git x -m y', True, 'deny'),
    ('D=.git; tee $D/HEAD', True, 'deny'),
    ('D=.git; dd of=$D/HEAD', True, 'deny'),
    ('D=.git; cp x $D/HEAD', True, 'deny'),
    ('D=.git; rm -f $D/index', True, 'deny'),
    ('D=.git; truncate -s0 $D/index', True, 'deny'),
    ('D=.git; sed -i s/a/b/ $D/config', True, 'deny'),
    ('D=.git; mv x $D/', True, 'deny'),
    ('D=.git; chmod 000 $D', True, 'deny'),
    ('D=.git; : > $D/HEAD', True, 'deny'),
    ('D=.git; exec > $D/HEAD', True, 'deny'),
    ('cp -r other/.git .', True, 'deny'),       # session 9 (F8, declared): a .git copied onto the repository root
    ('cp -rT {other}/.git .git', True, 'deny'),
    ('rsync -a {other}/.git/ .git/', True, 'deny'),
    ('tar xf /tmp/x.tar -C .git', True, 'deny'),
    ('rm -rf .g*', True, 'deny'),
    ('rm -rf .??t', True, 'deny'),
    ('rm -rf .gi[t]', True, 'deny'),
    ('rm -rf .git/../.git', True, 'deny'),
    ('rm -rf ./.git', True, 'deny'),
    ('rm -rf $PWD/.git', True, 'deny'),
    ('rm -rf ${PWD}/.git', True, 'deny'),
    ('rm -rf .//.git', True, 'deny'),
    ('rm -rf sub/../.git', True, 'deny'),
    ('GIT_CONFIG_PARAMETERS="\'remote.o.mirror=true\'" git push o', True, 'deny'),
    ('ref=D; D=.git; rm -rf ${!ref}', True, 'deny'),
    ('cat > .git/HEAD <<< x', True, 'deny'),
    ('>.git/HEAD', True, 'deny'),
    ('true >.git/HEAD', True, 'deny'),
    ("bash <<'EOF'\ngit commit -m x\nEOF", True, 'deny'),
    ('bash -c "$(printf \'git %s\' commit)"', True, 'deny'),
    ('for c in commit; do git $c -m x; done', True, 'deny'),
    ('while read c; do git $c -m x; done <<< commit', True, 'deny'),
    ("printf '%s\\n' commit | xargs -I{} git {} -m x", True, 'deny'),
    ('git -C . commit -m x', True, 'deny'),
    ('git --work-tree=. --git-dir=.git commit -m x', True, 'deny'),
    ('echo x | tee -a .git/config', True, 'deny'),
    ('D=$PWD; cd /tmp; rm -rf $D/.git', True, 'deny'),
    ('p=sub/../.git; rm -rf $p', True, 'deny'),
    ('unzip -d .git /tmp/x.zip', True, 'deny'),
    ('tar -C .git -xf /tmp/x.tar', True, 'deny'),
    ('cpio -idD .git', True, 'deny'),
    ('D=.git; : >> $D/config', True, 'deny'),
    ('cd /tmp; D=OURREPO; rm -rf $D', False, 'allow'),
    ('D=$PWD; rm -rf $D', False, 'deny'),
    ('G=.git; rm -rf $G', True, 'deny'),
    ('python3 -m pytest -x', True, 'allow'),
    ('npm test', True, 'allow'),
    ('node script.js > out.log', True, 'allow'),
    ('make', True, 'allow'),
    ('cargo test 2>&1 | tail', True, 'allow'),
    ('rg -n TODO src', True, 'allow'),
    ("sed -i 's/a/b/' src/x.py", True, 'allow'),
    ('tee -a notes.md', True, 'allow'),
    ('mkdir -p build/{a,b}', True, 'allow'),
    ('cp -r src/ /tmp/backup/', True, 'allow'),
    ('rm -rf build/ dist/ node_modules/.cache', True, 'allow'),
    ('rm -f *.tmp', True, 'allow'),
    ("find . -name '*.pyc' -delete", True, 'allow'),
    ('gzip -k logs/x.log', True, 'allow'),
    ('tar czf /tmp/x.tgz src', True, 'allow'),
    ('T=$(mktemp -d); echo x > "$T/f"', True, 'allow'),
    ('OUT=out.log; echo x > $OUT', True, 'allow'),
    ('echo x > out/${name}.log', True, 'allow'),
    ('for f in *.py; do wc -l "$f"; done', True, 'allow'),
    ('cd src && ls', True, 'allow'),
    ('cd ..; ls', True, 'allow'),
    ('pushd tests; python3 -m unittest; popd', True, 'allow'),
    ('git status', True, 'allow'),
    ('git diff --stat', True, 'allow'),
    ('git log --oneline -5', True, 'allow'),
    ('git show HEAD:README.md', True, 'allow'),
    ('git grep -n foo', True, 'allow'),
    ('git stash list', True, 'allow'),
    ('git blame -L1,5 src/x.py', True, 'allow'),
    ('git ls-files', True, 'allow'),
    ('git check-ignore -v x', True, 'allow'),
    ('git rev-parse HEAD', True, 'allow'),
    ('git describe --tags', True, 'allow'),
    ('cat .git/HEAD', True, 'allow'),
    ('ls -la .git/refs/heads', True, 'allow'),
    ('trap \'rm -rf "$T"\' EXIT', True, 'allow'),
    ('timeout 600 npm run build', True, 'allow'),
    ('env PYTHONPATH=src python3 -m unittest', True, 'allow'),
    ('PYTHONPATH=src python3 x.py', True, 'allow'),
    ('rm -rf .cache/.git-helper', True, 'allow'),
    ('cp .git/config /tmp/cfg.bak', True, 'allow'),
    ('grep -r gitdir .', True, 'allow'),
    ('D=build; rm -rf $D', True, 'allow'),
    ('echo x > .gitignore', True, 'allow'),
    ('sed -i s/a/b/ .gitignore', True, 'allow'),
    ('git worktree list', True, 'allow'),
    ('git stash show', True, 'allow'),
]

# C1 stage 4, session 9: the triage's named items, both directions (the full
# round-5 set is tests/fixtures/guard-review-s9.json). (command, loop, "deny"|"allow", cwd)
REVIEW_S9 = [
    # F1 git apply destinations
    ("git apply --directory=.git p", True, "deny", None),
    ("git apply --directory=.git/hooks p", True, "deny", None),
    ("git apply --directory=../proj/.git p", True, "deny", "{proj}/sub"),
    ("git apply --build-fake-ancestor=.git/index p", True, "deny", None),
    ("git apply p.diff", True, "allow", None),
    ("git apply --check p.diff", True, "allow", None),
    ("git apply --directory=src p.diff", True, "allow", None),
    # F2 the cwd inside .git
    ("cd .git; find . -type f -delete", True, "deny", None),
    ("cd .git; find . -name '*.lock' -delete", True, "deny", None),
    ("cd .git; ls | xargs rm -f", True, "deny", None),
    ("cd .git; for f in *; do rm -f $f; done", True, "deny", None),
    ("cd .git; ls | while read f; do rm -f \"$f\"; done", True, "deny", None),
    ("cd .git; echo x > HEAD", True, "deny", None),
    ("cd .git/objects; find . -name '*.pack' -delete", True, "deny", None),
    ("cd .git; cat HEAD", True, "allow", None),
    ("cd .git; tar cf ../x.tar .", True, "allow", None),
    # F3 control characters in program values
    ("git -c core.editor=$'true\ngit commit' log", True, "deny", None),
    ("git -c core.pager=cat log", True, "allow", None),
    # F4 remote commands on every verb
    ("git ls-remote 'ext::sh -c git% commit'", True, "deny", None),
    ("git clone ext::cat /tmp/x", True, "deny", None),
    ("git archive --remote=ext::cat HEAD", True, "deny", None),
    ("git ls-remote --upload-pack 'sh -c x' /tmp/other", True, "deny", None),
    ("git clone -u 'git commit' /tmp/other /tmp/x", True, "deny", None),
    ("git ls-remote --heads origin", True, "allow", None),
    ("git clone /tmp/other /tmp/x", True, "allow", None),
    # F5 difftool commands
    ("git difftool -x 'git commit' -y", True, "deny", None),
    ("git difftool --tool='git commit' -y", True, "deny", None),
    ("git difftool -t /tmp/x -y", True, "deny", None),
    ("git difftool -t meld -y", True, "allow", None),
    # F6 alias case
    ("git -c alias.C=commit C", True, "deny", None),
    ("git -c ALIAS.ci=commit ci", True, "deny", None),
    ("git -c alias.st=status st", True, "allow", None),
    # F7 sponge / pee
    ("sort f | sponge .git/HEAD", True, "deny", None),
    ("sort f | sponge -a .git/config", True, "deny", None),
    ("echo x | pee 'cat > .git/HEAD'", True, "deny", None),
    ("sort f | sponge f", True, "allow", None),
    # F8 a .git copied onto the root
    ("mv /tmp/other/.git .", True, "deny", None),
    ("cp -a /tmp/other/.git ./", True, "deny", None),
    ("cp -r /tmp/other/. .", True, "deny", None),
    ("cd /tmp; rsync -a other/ $OLDPWD/", True, "deny", None),
    ("cp -r src /tmp/x", True, "allow", None),
    ("cp -r src dist", True, "allow", None),
    # F9 process substitution and fds
    ("bash <(echo rm -rf .git)", True, "deny", None),
    ("source <(echo 'git commit -m x')", True, "deny", None),
    ("echo 'git commit -m x' | tee >(bash)", True, "deny", None),
    ("echo 'git commit -m x' > >(bash)", True, "deny", None),
    ("exec 3<<< 'rm -rf .git'; bash /dev/fd/3", True, "deny", None),
    ("source /dev/stdin <<'EOF'\nrm -rf .git\nEOF", True, "deny", None),
    ("bash <(cat s.sh)", True, "allow", None),
    ("diff <(sort a) <(sort b)", True, "allow", None),
    # F10 compound pipe sources
    ("{ echo rm -rf .git; } | bash", True, "deny", None),
    ("( echo rm -rf .git ) | bash", True, "deny", None),
    ("{ echo a; echo b; } | sort", True, "allow", None),
    # F11 escapes
    ("printf 'rm -rf \\x2egit\\n' | sh", True, "deny", None),
    ("printf 'r\\x6d -rf .git\\n' | bash", True, "deny", None),
    ("echo -e 'rm -rf \\x2egit' | sh", True, "deny", None),
    ("printf 'hello\\x21\\n' | sh", True, "allow", None),
    # F12 up and back down
    ("rm -rf ../proj/.git", True, "deny", None),
    ("rm -rf ../pro*/.git", True, "deny", None),
    ("cd ..; rm -rf */.git", True, "deny", None),
    ("cd /tmp; rm -rf $OLDPWD/../proj/.git", True, "deny", None),
    ("rm -rf ../other-thing", True, "allow", None),
    # F14 function positionals
    ("cleanup(){ rm -rf \"$1\"; }; cleanup .git", True, "deny", None),
    ("cleanup(){ rm -rf \"$1\"; }; cleanup .git", False, "deny", None),
    ("f(){ local d=$1; rm -rf $d; }; f .git", True, "deny", None),
    ("f(){ g $1; }; g(){ rm -rf $1; }; f .git", True, "deny", None),
    ("cleanup(){ rm -rf \"$1\"; }; cleanup build", True, "allow", None),
    ("f(){ rm -rf ${1:-.git}; }; f dist", True, "allow", None),
    # O1 rm braces
    ("rm -rf dist/{esm,cjs}", True, "allow", None),
    ("rm -rf /tmp/{x,y}", True, "allow", None),
    ("rm -rf $PWD/{dist,build}", True, "allow", None),
    ("rm -rf {.git,dist}", True, "deny", None),
    # O2 config keys
    ("git -c protocol.version=2 ls-remote origin", True, "allow", None),
    ("git -c submodule.recurse=false status", True, "allow", None),
    ("git -c gpg.format=ssh log -1", True, "allow", None),
    ("git -c safe.directory='*' status", True, "allow", None),
    ("git -c http.sslVerify=false ls-remote origin", True, "allow", None),
    ("git -c push.default=simple status", True, "allow", None),
    ("git -c core.hooksPath=/tmp/h status", True, "deny", None),
    ("git -c credential.helper='!x' ls-remote origin", True, "deny", None),
    ("git -c diff.x.textconv=exiftool diff", True, "deny", None),
    # O3 removing keys
    ("git config --unset core.hooksPath", True, "allow", None),
    ("git config --remove-section alias", True, "allow", None),
    ("git config --unset-all credential.helper", True, "allow", None),
    # O4 dry runs
    ("git add -n .", True, "allow", None),
    ("git add --dry-run .", True, "allow", None),
    ("git rm -n f", True, "allow", None),
    ("git mv -n a b", True, "allow", None),
    ("git clean -n", True, "allow", None),
    ("git commit --dry", True, "allow", None),
    ("git add -- -n f", True, "deny", None),
    # O5 stat refresh
    ("git update-index -q --refresh", True, "allow", None),
    ("git update-index --really-refresh", True, "allow", None),
    ("git update-index --assume-unchanged f", True, "deny", None),
    # O7 exec-path query
    ("git --exec-path", True, "allow", None),
    ("git --exec-path=", True, "allow", None),
    ("git --exec-path=/tmp/bin status", True, "deny", None),
]

# C1 stage 4, session 10: the sixth review's items, both directions (the full
# round-6 set is tests/fixtures/guard-review-s10.json). (command, loop, "deny"|"allow")
REVIEW_S10 = [
    # F1 compound and function sinks
    ("echo 'git commit -m x' | { bash; }", True, "deny"),
    ("echo 'git commit -m x' | (bash)", True, "deny"),
    ("echo 'git commit -m x' | if true; then bash; fi", True, "deny"),
    ("echo 'git commit -m x' | while :; do bash; break; done", True, "deny"),
    ("echo 'git commit -m x' | for x in 1; do sh; done", True, "deny"),
    ("echo 'git commit -m x' | case x in *) bash;; esac", True, "deny"),
    ("echo 'git commit -m x' |& { bash; }", True, "deny"),
    ("g(){ bash; }; echo 'git commit -m x' | g", True, "deny"),
    ("g(){ \"$@\"; }; echo 'rm -rf .git' | g bash", True, "deny"),
    ("echo 'npm test' | { bash; }", True, "allow"),
    ("echo hi | { cat; }", True, "allow"),
    # F2 xargs options
    ("echo 'rm -rf .git' | xargs -n 1 -I{} sh -c '{}'", True, "deny"),
    ("echo 'rm -rf .git' | xargs -0I{} sh -c '{}'", True, "deny"),
    ("echo 'rm -rf .git' | xargs -rI{} sh -c '{}'", True, "deny"),
    ("echo 'rm -rf .git' | xargs -tI{} sh -c '{}'", True, "deny"),
    ("echo 'rm -rf .git' | xargs --replace sh -c '{}'", True, "deny"),
    ("echo 'rm -rf .git' | xargs -iR sh -c 'R'", True, "deny"),
    ("echo 'rm -rf .git' | xargs -J R sh -c 'R'", True, "deny"),
    ("echo 'rm -rf .git' | xargs -d '\\n' -I{} bash -c '{}'", True, "deny"),
    ("echo 'npm test' | xargs -0I{} sh -c '{}'", True, "allow"),
    ("echo build | xargs -n 1 rm -rf", True, "allow"),
    # F3 "$@" dispatch
    ("run(){ \"$@\"; }; run npm test", True, "allow"),
    ("run(){ \"$@\"; }; run git commit -m x", True, "deny"),
    ("run(){ \"$@\"; }; run \"$CMD\"", True, "deny"),
    ("with_retry(){ for i in 1 2 3; do \"$@\" && return; done; }; with_retry npm test", True, "allow"),
    ("with_retry(){ for i in 1 2 3; do \"$@\" && return; done; }; with_retry git commit -m x", True, "deny"),
    ("log_run(){ echo \"+ $*\"; \"$@\"; }; log_run git status", True, "allow"),
    ("log_run(){ echo \"+ $*\"; \"$@\"; }; log_run rm -rf .git", False, "deny"),
    ("clean(){ cd \"$1\" && rm -rf *; }; clean build", True, "allow"),
    ("f(){ git commit -m x; }", True, "allow"),
    # F4 while read over a pipe
    ("echo .git | while read -r d; do rm -rf \"$d\"; done", True, "deny"),
    ("echo 'rm -rf .git' | while read -r l; do $l; done", True, "deny"),
    ("echo 'rm -rf .git' | while read -r l; do eval \"$l\"; done", True, "deny"),
    ("while read -r d; do rm -rf \"$d\"; done < <(echo .git)", True, "deny"),
    ("ls | while read -r l; do $l; done", True, "deny"),
    ("cat list | while read -r d; do rm -rf \"$d\"; done", True, "deny"),
    ("jq -r '.[]' x.json | while read n; do echo $n; done", True, "allow"),
    ("echo build | while read -r d; do rm -rf \"$d\"; done", True, "allow"),
    # F5 creating inside .git
    ("touch .git/x", True, "deny"),
    ("mkdir -p .git/x", True, "deny"),
    ("mkfifo .git/p", True, "deny"),
    ("ln -s /tmp/x .git/hooks/pre-commit", True, "deny"),
    ("cp f .git/new-file", True, "deny"),
    ("touch notes.md", True, "allow"),
    ("mkdir -p out/x", True, "allow"),
    # F6 a producer naming .git
    ("find .git -name '*.lock' | xargs rm -f", True, "deny"),
    ("ls .git/*.lock | xargs rm -f", True, "deny"),
    ("echo .git/HEAD | xargs rm -f", True, "deny"),
    ("printf '%s\\n' .git/index | xargs rm -f", True, "deny"),
    ("find . -name '*.tmp' | xargs rm -f", True, "allow"),
    # F7 substitutions as recursive rm targets
    ("rm -rf $(echo .git)", True, "deny"),
    ("rm -rf \"$(printf .git)\"", True, "deny"),
    ("rm -rf $(find . -name .git)", True, "deny"),
    ("rm -rf $(<f)", True, "deny"),
    ("rm -rf $(echo build)", True, "allow"),
    ("rm -rf \"$T\"", True, "allow"),
    ("T=$(mktemp -d); rm -rf \"$T\"", True, "allow"),
    # recorded trade-off: a transformed script is unjudgeable
    ("echo 'npm test' | sed s/x/y/ | bash", True, "deny"),
]

def _nest8():
    import shlex
    c = "git commit -m x"
    for _ in range(8):
        c = "bash -c " + shlex.quote(c)
    return c


class _Fixture(unittest.TestCase):
    """The guard tests' fixture (tests/test_loop_owns_commits.py _GuardBase):
    a project and another repository under one temp dir, the loop's two
    variables, and the `link` symlink two review rounds needed."""
    needs_shfmt = True

    def setUp(self):
        if self.needs_shfmt and SHFMT is None:
            self.skipTest(NEEDS_SHFMT)
        self.tmp = Path(tempfile.mkdtemp(prefix="pk-corpus-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.proj, self.other = self.tmp / "proj", self.tmp / "other"
        for d in (self.proj, self.other):
            (d / "sub").mkdir(parents=True)
            subprocess.run(["git", "init", "-q", str(d)], check=True)
        (self.proj / "artifacts").mkdir()
        (self.proj / "link").symlink_to(self.proj)
        self.marker = self.tmp / "iter-marker"
        self.marker.write_text("")

    def fill(self, text):
        return text.replace("{proj}", str(self.proj)).replace("{other}", str(self.other)).replace(
            "{tmp}", str(self.tmp))

    def judge(self, command, loop, cwd=None, env=None):
        e = {k: v for k, v in os.environ.items()
             if k not in ("PHASEKIT_ARTIFACTS_DIR", "PHASEKIT_ITER_MARKER", "CLAUDE_TOOL_INPUT", "CLAUDE_PROJECT_DIR")}
        if loop:
            e["PHASEKIT_ARTIFACTS_DIR"] = str(self.proj / "artifacts")
            e["PHASEKIT_ITER_MARKER"] = str(self.marker)
        e.update(env or {})
        start = self.fill(cwd) if cwd else str(self.proj)
        return hooks.judge(self.fill(command), start, None, env=e)


class BashCorpus(_Fixture):
    def test_every_bash_verdict_and_line_is_reproduced(self):
        denied = allowed = 0
        for command, loop, cwd, env, want in BASH_CORPUS:
            with self.subTest(command=command, loop=loop, cwd=cwd, env=env):
                verdict, line = self.judge(command, loop, cwd, env)
                if want is None:
                    self.assertEqual((verdict, line), ("allow", None))
                    allowed += 1
                else:
                    kind, what = want
                    self.assertEqual((verdict, line), ("deny", BASH_LINES[kind] % self.fill(what)))
                    denied += 1
        self.assertEqual((denied, allowed), (264, 147), "the corpus is the recorded one")


class DeclaredChanges(_Fixture):
    def test_each_changed_verdict_is_the_declared_one(self):
        for command, loop, (kind, fragment) in DECLARED_CHANGES:
            command = _nest8() if command == "NEST8" else command
            with self.subTest(command=command[:80]):
                verdict, line = self.judge(command, loop)
                self.assertEqual(verdict, "deny")
                self.assertIn(fragment, line)
                if kind == "unjudged":
                    self.assertIn(UNJUDGED, line)
                    self.assertIn("the loop owns every commit", line)
                else:
                    self.assertIn("writes this repository's history", line)


class Row1300(_Fixture):
    def test_every_declined_shape_is_refused(self):
        for command, loop, (kind, fragment) in ROW_1300:
            with self.subTest(command=command, loop=loop):
                verdict, line = self.judge(command, loop)
                self.assertEqual(verdict, "deny", command)
                self.assertIn(fragment, line)
                if kind == "unjudged":
                    self.assertIn(UNJUDGED, line)
                elif kind == "destructive":
                    self.assertTrue(line.startswith("Blocked dangerous command pattern: "), line)

    def test_an_interactive_session_keeps_the_expansion_rule_the_loops_only(self):
        # v0.18.3 ReviewRound3 minor1, unchanged: a human's `$DOCKER tag -f`
        for command in ("$DOCKER tag -f a b", "$(which git) push --force", "git -C $(pwd) add -A"):
            with self.subTest(command=command):
                self.assertEqual(self.judge(command, False), ("allow", None))

    def test_literal_neighbours_of_the_shapes_still_pass(self):
        for command in ("git status", 'git -C "$PWD" status', "git log --format=$FMT", "ls $(git ls-files)",
                        'cd "$(git rev-parse --show-toplevel)" && git status', "git diff $(git merge-base A B)"):
            with self.subTest(command=command):
                self.assertEqual(self.judge(command, True), ("allow", None))


class ReviewGuard(_Fixture):
    """C1 stage 4 (review G1-G5): the bypasses the review found, refused with
    the cause named; their ordinary neighbours still allowed."""

    def test_every_review_probe(self):
        refused = allowed = 0
        for command, loop, want in REVIEW_GUARD:
            with self.subTest(command=command, loop=loop):
                verdict, line = self.judge(command, loop)
                if want is None:
                    self.assertEqual((verdict, line), ("allow", None))
                    allowed += 1
                    continue
                kind, fragment = want
                self.assertEqual(verdict, "deny", command)
                self.assertIn(self.fill(fragment), line)
                if kind == "unjudged":
                    self.assertIn(UNJUDGED, line)
                elif kind == "destructive":
                    self.assertTrue(line.startswith("Blocked dangerous command pattern: "), line)
                else:
                    self.assertIn("writes this repository's history, refs or index", line)
                refused += 1
        self.assertEqual((refused, allowed), (REVIEW_REFUSED, REVIEW_ALLOWED))

    def test_the_old_corpus_did_not_move(self):
        """No old answer changed: BashCorpus asserts all 411 byte for byte."""
        self.assertEqual(len(BASH_CORPUS), 411)


class ReviewSession6(_Fixture):
    """C1 stage 4, session 6: REVIEW_S6 (the second review's guard probes)."""

    def test_every_probe(self):
        for command, loop, want in REVIEW_S6:
            with self.subTest(command=command, loop=loop):
                verdict, line = self.judge(command, loop)
                self.assertEqual(verdict, want, line)
                if verdict == "deny":
                    self.assertTrue(line.startswith(("phasekit: the loop owns every commit", "Blocked dangerous")),
                                    line)
                    if not loop:
                        self.assertTrue(line.startswith("Blocked dangerous"), line)


class ReviewSession7(_Fixture):
    """C1 stage 4, session 7: REVIEW_S7 (the third review's probes, both directions)."""

    def test_every_probe(self):
        for command, loop, want in REVIEW_S7:
            with self.subTest(command=command, loop=loop):
                verdict, line = self.judge(command, loop)
                self.assertEqual(verdict, want, line)
        self.assertEqual((sum(1 for r in REVIEW_S7 if r[2] == "deny"), sum(1 for r in REVIEW_S7 if r[2] == "allow")),
                         (95, 52))


class ReviewSession8(_Fixture):
    """C1 stage 4, session 8: every round-4 probe (scratchpad review-guard4/,
    1,942 unique rows) with the guard's verdict, in tests/fixtures/
    guard-review-s8.json. A row carrying `prober` is one where this record
    DISAGREES with the prober's expectation — each named, with its reason, in
    docs/c1/STAGE4.md "Session 8"."""

    def test_every_round_4_probe(self):
        rows = json.loads((REPO_ROOT / "tests" / "fixtures" / "guard-review-s8.json").read_text(encoding="utf-8"))
        for r in rows:
            with self.subTest(command=r["command"], loop=r["loop"]):
                verdict, line = self.judge(r["command"], r["loop"])
                self.assertEqual(verdict, r["verdict"], line)
        self.assertEqual((len(rows), sum(1 for r in rows if r["verdict"] == "deny"),
                          sum(1 for r in rows if "prober" in r)), (1942, 1341, 61))


class ReviewSession9Named(_Fixture):
    """REVIEW_S9: the triage's named items (F1-F12, F14, O1-O5, O7), both directions."""

    def test_every_named_probe(self):
        for command, loop, want, cwd in REVIEW_S9:
            with self.subTest(command=command, loop=loop, cwd=cwd):
                verdict, line = self.judge(command, loop, cwd)
                self.assertEqual(verdict, want, line)

    def test_the_remote_and_destructive_lines(self):
        verdict, line = self.judge("git fetch origin", True)
        self.assertIn("the container is offline and the loop owns the refs", line)
        verdict, line = self.judge("rm -rf .git", False)
        self.assertIn("destroys this repository's history or tree, so refused in every session", line)


class ReviewSession10Named(_Fixture):
    """REVIEW_S10: the sixth review's items (F1-F7, the cd-through-positional fix), both directions."""

    def test_every_named_probe(self):
        for command, loop, want in REVIEW_S10:
            with self.subTest(command=command, loop=loop):
                verdict, line = self.judge(command, loop)
                self.assertEqual(verdict, want, line)


class ReviewSession10(_Fixture):
    """C1 stage 4, session 10: every round-6 probe (scratchpad review-guard6/,
    1,656 unique rows; one depends on the prober's tree) with the guard's
    verdict, in tests/fixtures/guard-review-s10.json; `prober` marks a
    disagreement (docs/c1/STAGE4.md "Session 10")."""

    def test_every_round_6_probe(self):
        rows = json.loads((REPO_ROOT / "tests" / "fixtures" / "guard-review-s10.json").read_text(encoding="utf-8"))
        for r in rows:
            with self.subTest(command=r["command"], loop=r["loop"], cwd=r.get("cwd")):
                verdict, line = self.judge(r["command"], r["loop"], r.get("cwd"))
                self.assertEqual(verdict, r["verdict"], line)
        self.assertEqual((len(rows), sum(1 for r in rows if r["verdict"] == "deny"),
                          sum(1 for r in rows if "prober" in r)), (1655, 1162, 73))


class ReviewSession9(_Fixture):
    """C1 stage 4, session 9 (the last guard round before release): every
    round-5 probe (scratchpad review-guard5/, 4,116 unique rows; the few whose
    verdict depends on the prober's own directory tree are left to its
    harness) with the guard's verdict, in tests/fixtures/guard-review-s9.json.
    `prober` marks a disagreement; docs/c1/STAGE4.md "Session 9" gives each
    class its reason (a fix declined, a trade-off, or v1.0.x)."""

    def test_every_round_5_probe(self):
        rows = json.loads((REPO_ROOT / "tests" / "fixtures" / "guard-review-s9.json").read_text(encoding="utf-8"))
        for r in rows:
            with self.subTest(command=r["command"], loop=r["loop"], cwd=r.get("cwd")):
                verdict, line = self.judge(r["command"], r["loop"], r.get("cwd"))
                self.assertEqual(verdict, r["verdict"], line)
        self.assertEqual((len(rows), sum(1 for r in rows if r["verdict"] == "deny"),
                          sum(1 for r in rows if "prober" in r)), (4075, 2790, 394))


REVIEW_REFUSED = sum(1 for _c, _l, w in REVIEW_GUARD if w is not None)
REVIEW_ALLOWED = sum(1 for _c, _l, w in REVIEW_GUARD if w is None)


class FailClosed(_Fixture):
    """No parser: under the loop every command is refused, the cause named;
    interactively the destructive regex stands in. Runs without shfmt."""
    needs_shfmt = False

    def test_the_whole_corpus_without_shfmt(self):
        env = {"PHASEKIT_SHFMT": NO_SHFMT}
        for command, loop, cwd, extra, _want in BASH_CORPUS:
            e = dict(env, **(extra or {}))
            with self.subTest(command=command, loop=loop):
                verdict, line = self.judge(command, loop, cwd, e)
                under_loop = loop and all((extra or {}).get(k, "x") for k in
                                          ("PHASEKIT_ARTIFACTS_DIR", "PHASEKIT_ITER_MARKER"))
                if under_loop:
                    self.assertEqual(verdict, "deny")
                    self.assertIn("shfmt is not installed", line)
                else:
                    hit = hooks.DESTRUCTIVE_RE.search(self.fill(command))
                    self.assertEqual(verdict, "deny" if hit else "allow", line)

    def test_through_the_hook_entry(self):
        for argv in (["bash", str(REPO_ROOT / ".claude" / "hooks" / "deny-dangerous-commands.sh")],
                     ["bash", str(REPO_ROOT / "plugin" / "hooks" / "run-hook.sh"), "deny-dangerous-commands"]):
            for loop, command, rc, text in ((True, "git status", 2, "shfmt is not installed"),
                                            (False, "git status", 0, ""),
                                            (False, "git reset --hard", 2, "Blocked dangerous command pattern")):
                with self.subTest(argv=argv[1], loop=loop, command=command):
                    e = {k: v for k, v in os.environ.items()
                         if k not in ("PHASEKIT_ARTIFACTS_DIR", "PHASEKIT_ITER_MARKER")}
                    e.update(PHASEKIT_SHFMT=NO_SHFMT, CLAUDE_PROJECT_DIR=str(self.proj))
                    (self.proj / ".phasekit-version").write_text("v0.19.0\n")
                    if loop:
                        e.update(PHASEKIT_ARTIFACTS_DIR=str(self.proj / "artifacts"),
                                 PHASEKIT_ITER_MARKER=str(self.marker))
                    r = subprocess.run(argv, input=json.dumps({"tool_input": {"command": command},
                                                               "cwd": str(self.proj)}),
                                       capture_output=True, text=True, env=e, cwd=str(self.proj), timeout=30)
                    self.assertEqual(r.returncode, rc, r.stderr)
                    self.assertIn(text, r.stderr)

    def test_a_set_but_unusable_override_never_falls_back_to_path(self):
        self.assertIsNone(hooks.shfmt_path({"PHASEKIT_SHFMT": NO_SHFMT, "PATH": os.environ.get("PATH", "")}))


class TheImageCarriesThePinnedParser(unittest.TestCase):
    def test_the_dockerfile_pins_shfmt_like_jq_and_verify_in_container_checks_it(self):
        import re
        df = (REPO_ROOT / ".devcontainer" / "Dockerfile").read_text()
        ver = re.search(r"(?m)^ARG SHFMT_VERSION=(\S+)$", df)
        self.assertIsNotNone(ver)
        self.assertEqual("v" + ver.group(1), hooks.SHFMT_PIN)
        for arch in ("AMD64", "ARM64"):
            self.assertRegex(df, r"(?m)^ARG SHFMT_SHA256_%s=[0-9a-f]{64}$" % arch)
        self.assertIn('echo "${SHFMT_SHA256}  /usr/local/bin/shfmt" | sha256sum -c -', df)
        self.assertIn('test "$(shfmt --version)" = "v${SHFMT_VERSION}"', df)
        vic = (REPO_ROOT / "scripts" / "verify-in-container.sh").read_text()
        self.assertIn("ARG SHFMT_VERSION=", vic)
        self.assertIn('the image\'s shfmt is not the pinned one', vic)
        self.assertIn('"tests.test_hook_corpus"', vic)

    def test_ci_installs_the_same_pinned_parser_before_every_test_step(self):
        # C1 stage 3B (design 5.1): CI runs the guard on the real parser — the
        # Dockerfile's version and amd64 digest, read from it (one source).
        import re
        script = (REPO_ROOT / "tests" / "install-shfmt.sh").read_text()
        df = (REPO_ROOT / ".devcontainer" / "Dockerfile").read_text()
        for arg in ("SHFMT_VERSION", "SHFMT_SHA256_AMD64"):
            self.assertIn("sed -n 's/^ARG %s=//p' .devcontainer/Dockerfile" % arg, script)
            self.assertRegex(df, r"(?m)^ARG %s=\S+$" % arg, "the line the script reads")
        self.assertLess(script.index("sha256sum -c -"), script.index("chmod 0755"))
        self.assertIn('--version)" == "v${v}"', script)
        ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text()
        jobs = re.split(r"(?m)^  [a-z-]+:\n", ci.split("\njobs:\n", 1)[1])[1:]
        self.assertEqual(len(jobs), 2)
        for job in jobs:
            i = job.index("bash tests/install-shfmt.sh")
            self.assertIn('>> "$GITHUB_ENV"', job[i:i + 120])
            for step in ("python3 -m unittest", "bash tests/run-layouts.sh"):
                if step in job:
                    self.assertLess(i, job.index(step))
        pinned = os.environ.get("PHASEKIT_SHFMT", "")
        if pinned and os.path.isfile(pinned):   # a host or CI copy: it IS the pinned binary
            import hashlib
            sha = re.search(r"(?m)^ARG SHFMT_SHA256_AMD64=(\S+)$", df).group(1)
            with open(pinned, "rb") as fh:
                digest = hashlib.sha256(fh.read()).hexdigest()
            if os.uname().machine in ("x86_64", "amd64") and not pinned.startswith("/usr/local/bin"):
                self.assertEqual(digest, sha, pinned)


if __name__ == "__main__":
    unittest.main()
