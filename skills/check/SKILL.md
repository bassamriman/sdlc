---
name: check
description: Evidence gate - run the stack's test, typecheck and lint sequence and unblock the commit only when the exact working tree is green. Use before every commit and before claiming anything is done.
allowed-tools: Bash(python3:*), Read
---
Run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/check.py"` and report its output verbatim. It stops at the first failure and records the working tree on success; the commit hook compares that record.

A tracked `sdlc.check.json` at the repo root is the definition (`check`, `commands`, `ratchet`); `.sdlc/stack.json` only without one. The green record is bound to it, and only a PR a human merges changes it.

Rules:
- No "done", "fixed" or "passing" claim without this run's output in the same message.
- On FAIL: show the failing command and the relevant lines, fix the cause, rerun. Never weaken a test or silence a check to get green. If the cause is unclear after one look, `/sdlc:debug`.
- `MISSING` means a declared step's tool cannot start: red, lint and format too. Fix the definition (runner form: `uvx ruff check .`, `npx eslint .`) or install the tool, then rerun.
- `RATCHET` means the step was already red on the base: it passes while the count of findings does not grow. Never raise the number.
- `WAIT` means the fleet's check slots are all busy; it runs when one frees, so give the call a long timeout and never kill and bypass it.
- To wait for a check another call started in this clone: `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/check.py" --wait` prints its result and exits with its verdict (2: none runs and none is recorded for this tree). Never loop on `pgrep`: such loops find each other and never end.
- `perf` runs after the others when front-end files differ from the base: a failing command or a missed budget is red like a test. Setting it up: `${CLAUDE_PLUGIN_ROOT}/skills/check/references/perf.md`. Never raise or delete a budget to get green without the human's yes.
- `SKIP` means the pack has no command for that step; say so. `RED: nothing ran` means stack.json is empty: fill it.

Next: commit (`git commit`), or `/sdlc:wrap` when the task is done.
- `no .sdlc/stack.json` or `malformed .sdlc/stack.json` (exit 2) means the gate could not run: do what the line says (`/sdlc:init`, or fix the JSON), then rerun. Do not commit.

When green, commit with the record (`${CLAUDE_PLUGIN_ROOT}/skills/check/references/record.md`): Assumptions, Design, and Pitfalls fixed or deferred; a commit that changes source also updates `docs/design/<branch>.md`. The commit gate refuses a commit without them. In a fleet session, then continue to the next slice of the plan (`/sdlc:red`) without ending the turn; stop only when the plan is done, a gate is denied, or a decision is needed.
