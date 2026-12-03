"""Prompts and the light / maintenance modes (design §2 "Light and
maintenance modes are prompt prefixes plus caps and refusal sets, as today").

Ported from scripts/run-until-done.sh at 395cd98: compose_maintenance_prompt
(4251-4290), light_verify_configured (7583-7596), compose_light_prompt
(7598-7633), compose_contracts_prompt (7635-7683), write_light_escalation
(7685-7718), maybe_escalate_light_commit (7720-7740), run_light_final_review
(7742-7823). New in C1 (design §4.2 case 4): VERDICT_REASK_PROMPT, the one
re-ask by --resume that replaces the no-verdict retry's second prompt.

The texts are the bash heredocs byte for byte.
"""

import os
import re
import subprocess
import sys

from . import jsonio
from .ctx import S, out, err, now_iso, now_s, mktemp, rm_f, read_text, newer
from .landing import LoopExit

LIGHT_OVERRIDES = (
    '=== PHASEKIT LIGHT MODE (this session) ===\n'
    'This session runs in LIGHT execution mode: the task was triaged as small\n'
    '(single-surface, low blast radius). Reduced ceremony applies. These rules\n'
    'OVERRIDE the standard operating rules (your system prompt) wherever they conflict:\n'
    '- Treat the whole task as ONE collapsed phase: build + verify + review in a\n'
    '  single pass. Do not decompose it into multiple phases.\n'
    '- Do NOT use the strategy-planner or architecture-red-team subagents.\n'
    '- The code-reviewer subagent still reviews the change before you finish.\n'
    '- The pre-commit verify gate is unchanged and mandatory. The default-model\n'
    '  final review that follows your turn runs the FULL tier; you run the FAST\n'
    '  tier: `phasekit verify` BEFORE you write the completion\n'
    '  record (the gate runs full exactly when artifacts/project-complete.json\n'
    '  exists), make it pass, then write the record and end your turn.\n'
    "- Stay strictly inside the task's scope. Scaffold-class or config-surface\n"
    '  edits beyond the task escalate the run instead of committing.\n'
    "- Mark the task's phase complete in docs/PHASES.md as part of the change.\n"
    '- When the task is done and verify passes, write\n'
    '  artifacts/project-complete.json (do not write phase-approval.json for\n'
    '  intermediate ceremony).\n'
    '- If you are blocked, or the task turns out bigger than triaged (schema, API\n'
    '  contract, or dependency changes; multi-surface edits; unclear acceptance),\n'
    '  write artifacts/phase-blocked.json and stop. Escalation to a standard\n'
    '  full-ceremony run is automatic — do not grind.\n'
    '- The loop owns every commit: never run git commands that write history, refs or the index (commit, add, rm, mv, reset, restore, checkout, switch, stash, merge, rebase, cherry-pick, revert, tag, branch -f/-D, update-ref, worktree, push) — the command guard refuses them. Write your verdict artifact; the loop commits it, verify-gated. To undo an edit of your own, edit the file back (`git show HEAD:<path> > <path>` restores the committed bytes).\n'
    '- Scratch files go in artifacts/scratch/ (ignored, never committed, cleared when an iteration starts) or /tmp — never elsewhere in the tree: the loop commits everything else it finds.\n'
    '=== END LIGHT MODE OVERRIDES ===\n'
    '\n'
)

MAINTENANCE_OVERRIDES = (
    '=== PHASEKIT MAINTENANCE MODE (this session) ===\n'
    'This session runs in MAINTENANCE execution mode: the task pays down debt the\n'
    'loop measured — artifacts/lint-baseline.json (provenance citations in code,\n'
    'tests that read source or docs as text, modules and docs over their size\n'
    'limits, expired aliases), a test suite over its time budget, ledgers to\n'
    'settle, LEARNINGS to curate, contracts or gate scripts to refresh. These\n'
    'rules OVERRIDE the standard operating rules (your system prompt) wherever\n'
    'they conflict:\n'
    '- There are NO acceptance criteria and NO change request for this task: the\n'
    '  intake names the planned paths and a one-line purpose. Work only on them.\n'
    '- artifacts/lint-baseline.json is the work list: a count you bring down is\n'
    '  rewritten downward at the landing; a count you raise is refused.\n'
    '- Add NO file under a code root (src/ app/ server/ packages/ orchestrator/\n'
    '  worker/): edit and delete there freely; an addition there belongs to a\n'
    '  product iteration and the landing refuses it. New tests, docs, fixtures\n'
    '  and artifacts are fine.\n'
    '- Behaviour never changes: a test you rewrite pins the same behaviour through\n'
    "  the module's interface; a module you split keeps its public surface.\n"
    '- Every landing runs the FULL verify tier (you are editing tests). Run\n'
    '  `phasekit verify` before you write your record and make it pass.\n'
    '- When the planned paths are done, write artifacts/project-complete.json\n'
    '  (the loop stamps it kind: maintenance); for an intermediate landing of a\n'
    '  long diet write artifacts/phase-approval.json. Both carry `deferrals` and\n'
    '  `closes` as usual.\n'
    '- If the planned paths turn out to need a code-root addition or a behaviour\n'
    '  change, write artifacts/phase-blocked.json saying what, and stop.\n'
    '- The loop owns every commit: never run git commands that write history, refs or the index (commit, add, rm, mv, reset, restore, checkout, switch, stash, merge, rebase, cherry-pick, revert, tag, branch -f/-D, update-ref, worktree, push) — the command guard refuses them. Write your verdict artifact; the loop commits it, verify-gated. To undo an edit of your own, edit the file back (`git show HEAD:<path> > <path>` restores the committed bytes).\n'
    '- Scratch files go in artifacts/scratch/ (ignored, never committed, cleared when an iteration starts) or /tmp — never elsewhere in the tree: the loop commits everything else it finds.\n'
    '=== END MAINTENANCE MODE OVERRIDES ===\n'
    '\n'
)

LIGHT_REVIEW_PROMPT = (
    'You are the FINAL REVIEWER for a phasekit LIGHT-mode task, running on the\n'
    'default model. A cheaper model built the change now sitting uncommitted in\n'
    'this working tree; your review is the last gate before the wrapper creates\n'
    'the final commit.\n'
    '\n'
    'Do, in order:\n'
    '1. Read artifacts/project-complete.json, docs/PHASES.md (the current task),\n'
    '   and the uncommitted work: git status, git diff HEAD, and untracked files.\n'
    '2. Review the change for correctness, completeness against the task, scope\n'
    '   containment, and quality. Fix any defect you find directly in the working\n'
    '   tree with minimal edits. Do NOT expand scope or refactor beyond the task.\n'
    '   Answer the two mandatory review checks (docs/QUALITY_GATES.md "DRY and\n'
    '   reuse gate"): does this behaviour already exist elsewhere in the repo (if\n'
    '   so the change uses it, or the record says why not), and does the change\n'
    "   keep every docs/project/RULES.md rule it touches (the record's\n"
    '   `rules_touched` names them)? A NO without a reason is a MAJOR defect: fix\n'
    '   it as above.\n'
    '3. If the work is fundamentally unsound or clearly outgrew a light task,\n'
    '   delete artifacts/project-complete.json, write artifacts/phase-blocked.json\n'
    '   explaining why, and stop.\n'
    '4. Otherwise re-write artifacts/project-complete.json — keep its shape,\n'
    '   update the summary if you changed anything — so the wrapper can commit.\n'
    '5. LAST, run `phasekit verify` (the FULL tier: the record\n'
    "   exists). It runs the gate exactly as the wrapper's commit will, and a\n"
    '   green verdict is REUSED by that commit instead of run again — so change\n'
    '   nothing after it. If it is red, fix and run it again.\n'
    '\n'
    'The loop owns every commit: never run git commands that write history, refs or the index (commit, add, rm, mv, reset, restore, checkout, switch, stash, merge, rebase, cherry-pick, revert, tag, branch -f/-D, update-ref, worktree, push) — the command guard refuses them. Write your verdict artifact; the loop commits it, verify-gated. To undo an edit of your own, edit the file back (`git show HEAD:<path> > <path>` restores the committed bytes).\n'
    'Scratch files go in artifacts/scratch/ (ignored, never committed, cleared when an iteration starts) or /tmp — never elsewhere in the tree: the loop commits everything else it finds.\n'
)

_CONTRACTS_HEAD = (
    '=== CROSS-PROJECT CONTRACTS (this repo declares dependencies) ===\n'
    "This repo's contracts.yaml declares dependencies on other projects'\n"
    'interfaces. Their authoritative contracts are vendored in this repo and\n'
    'mirrored read-only under ${PHASEKIT_CONTRACTS_DIR:-/contracts}:\n'
    '\n'
)

_CONTRACTS_TAIL = (
    '\n'
    '\n'
    'Rules for this session, which OVERRIDE any inference you would otherwise make:\n'
    '- The vendored contract is AUTHORITATIVE. Read it before writing any code that\n'
    '  crosses that boundary — field names, types, status codes, exit codes,\n'
    '  env var names, artifact shapes.\n'
    '- GUESSING IS FORBIDDEN. Do not infer a field name from a variable name, a\n'
    '  fixture, a task description, or an older version of the interface. Three\n'
    '  shipped defects in one week came from exactly that.\n'
    '- Do NOT edit a vendored contract to make your code or tests pass. It is a\n'
    "  cache of someone else's file; the pre-commit gate compares it byte-for-byte\n"
    '  against the mounted original and will refuse the commit.\n'
    '- If the contract genuinely changed, run:\n'
    '    phasekit contracts refresh\n'
    "  then reconcile this repo's code and tests with the refreshed contract and\n"
    '  commit both together.\n'
    '=== END CONTRACTS ===\n'
    '\n'
)

# C1 (design §4.2 case 4; declared retirement §1.1 of the v0.6.x retry
# prompt): the turn ended with neither the artifact nor a structured verdict.
VERDICT_REASK_PROMPT = """Your previous turn ended without writing a verdict artifact and without a
structured verdict, and this working tree has uncommitted changes nothing claims.
Note: anything you had running in the background is already dead. Do not wait for it and do not restart it.
End this turn with the verdict: write exactly one artifact AND make your final message the same verdict:
- artifacts/phase-update.json — real progress, the phase is not finished. Almost always right.
- artifacts/phase-approval.json — the phase is genuinely complete.
- artifacts/phase-blocked.json — you cannot proceed without external input.
- artifacts/project-complete.json — the whole project is done.
Inspect the tree first (git status, git diff), then write the artifact. Do not start new work.
The loop owns every commit: never run git commands that write history, refs or the index.
"""


def _write_temp(text):
    p = mktemp()
    with open(p, "w", encoding="utf-8", errors="surrogateescape") as fh:
        fh.write(text)
    return p


def light_verify_configured():
    """light_verify_configured (7583-7596)."""
    if os.environ.get("PHASEKIT_VERIFY_CMD", ""):
        return True
    vs = os.path.join(S.ROOT_DIR, "scripts", "phasekit-verify.sh")
    if not os.path.isfile(vs):
        return False
    txt = read_text(vs, "") or ""
    return not re.search(r"^PHASEKIT_VERIFY_CONFIGURED=0", txt, re.M)


def _base(base_prompt):
    return read_text(base_prompt, "") or ""


def compose_light_prompt(base_prompt):
    """compose_light_prompt (7598-7633): the composed prompt's path."""
    return _write_temp(LIGHT_OVERRIDES + _base(base_prompt))


def compose_maintenance_prompt(base_prompt):
    """compose_maintenance_prompt (4251-4290): the composed prompt's path."""
    return _write_temp(MAINTENANCE_OVERRIDES + _base(base_prompt))


def compose_contracts_prompt(base_prompt):
    """compose_contracts_prompt (7635-7683): the composed prompt's path, or
    "" when the repo declares nothing (the prompt is then unchanged)."""
    decl = os.path.join(S.ROOT_DIR, "contracts.yaml")
    checker = os.path.join(S.ENGINE_DIR or S.ROOT_DIR, "scripts", "phasekit-contracts.py")
    listing = ""
    if os.path.isfile(decl) and os.path.isfile(checker):
        try:
            r = subprocess.run(["python3", checker, "--repo", S.ROOT_DIR, "status"], capture_output=True,
                               text=True, errors="surrogateescape")
            listing = r.stdout.rstrip("\n")
        except OSError:
            listing = ""
    if not listing or "dependency(ies) declared" not in listing:
        return ""
    return _write_temp(_CONTRACTS_HEAD + listing + _CONTRACTS_TAIL + _base(base_prompt))


def write_light_escalation(trigger, reason, iteration=0):
    """write_light_escalation (7685-7718)."""
    detail = ""
    vf, bp = S.art("phase-verify-failed.json"), S.art("phase-blocked.json")
    if os.path.isfile(vf):
        v = jsonio.load(vf)
        lt = v.get("log_tail") if isinstance(v, dict) else None
        detail = jsonio.raw(lt if lt is not None else "")
        if not isinstance(v, dict):
            detail = ""
        # `tail -c 2000` of jq -r's output (its trailing newline included)
        b = (detail + "\n").encode("utf-8", "surrogateescape")[-2000:]
        detail = b.decode("utf-8", "surrogateescape").rstrip("\n")
    elif os.path.isfile(bp):
        v = jsonio.load(bp)
        detail = jsonio.raw(v.get("reason") if isinstance(v, dict) and v.get("reason") is not None else "") if isinstance(v, dict) else ""
    jsonio.write(S.art("light-escalation.json"), {
        "light_escalation": True,
        "trigger": trigger,
        "reason": reason,
        "detail": detail,
        "model": os.environ.get("ANTHROPIC_MODEL", "") or "default",
        "iterations_used": int(iteration or 0),
        "next_step": "re-queue as a standard (full-ceremony, default-model) iteration",
        "ts": now_iso(),
    })
    err("run-until-done: LIGHT ESCALATION (%s) — %s. See artifacts/light-escalation.json; the task should be re-queued as standard." % (trigger, reason))


def maybe_escalate_light_commit(rc, iteration=0):
    """maybe_escalate_light_commit (7720-7740): raises LoopExit(2) on escalation."""
    if S.ITERATION_MODE != "light":
        return
    if rc == 4 or os.path.isfile(S.art("scope-refusal.json")):
        write_light_escalation("scope", "out-of-scope edit during a light task (scope containment escalates instead of warning)", iteration)
        raise LoopExit(2)
    bp = S.art("phase-blocked.json")
    if os.path.isfile(bp):
        v = jsonio.load(bp)
        if isinstance(v, dict) and v.get("blocker_kind") == "branch-integrity":
            write_light_escalation("branch_integrity", "the squash onto %s was refused (see phase-blocked.json)" % S.SQUASH_TARGET, iteration)
            raise LoopExit(2)
        write_light_escalation("verify_failures", "pre-commit verify failed %s times" % S.VERIFY_MAX_ATTEMPTS, iteration)
        raise LoopExit(2)


def run_light_final_review(run_turn, took_control_inferred, completion_guard_ended_turn):
    """run_light_final_review (7742-7823). run_turn(prompt, mode, iter, retry)
    -> rc runs one turn (the loop's run_once). Returns REVIEW_ENDED (True when
    the deadline watchdog ended the review before it finished)."""
    from . import commit, landing, ledger
    review_prompt = _write_temp(LIGHT_REVIEW_PROMPT)
    out("Light mode: final review pass on the default model before the final commit.")
    rstart = now_s()
    mk = S.ITER_START_MARKER + ".review"
    try:
        with open(mk, "a"):
            pass
        os.utime(mk, None)
    except OSError:
        pass
    saved = os.environ.get("ANTHROPIC_MODEL")
    os.environ["ANTHROPIC_MODEL"] = ""
    try:
        rrc = run_turn(review_prompt, "new", "light-review", 0)
    finally:
        if saved is None:
            os.environ.pop("ANTHROPIC_MODEL", None)
        else:
            os.environ["ANTHROPIC_MODEL"] = saved
    rm_f(review_prompt)
    ended = False
    y = S.art("logs/.deadline-yield")
    if (os.path.isfile(y) and newer(y, mk)) or (
            not completion_guard_ended_turn(mk, rrc) and took_control_inferred(rstart, "review", rrc)):
        S.TOOK_CONTROL = 1
        ended = True
        commit.release_stale_index_lock()
        if os.path.isfile(S.art("project-complete.json")):
            landing.carry_completion_record()
        out("deadline watchdog: took control — the light review's turn was ended before it finished; the completion is not landed this session (the build is wrapped up; the next session re-claims it).")
    elif completion_guard_ended_turn(mk, rrc):
        out("completion guard: the review committed the completion record itself — its turn was ended there (v0.18.1); landing it.")
        commit.release_stale_index_lock()
    else:
        ledger.cost_sample("r", now_s() - rstart)
    rm_f(mk)
    if rrc != 0:
        err("WARN: light final-review pass exited %d — proceeding to the verify-gated final commit anyway." % rrc)
    return ended
