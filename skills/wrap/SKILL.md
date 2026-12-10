---
name: wrap
description: Finish - run the evidence gate, get an independent review of the whole diff, simplify, and produce the 60-second summary (what, why, trade-offs, next) plus the commit message. Use at the end of a task or in the last 10 minutes of a timebox.
allowed-tools: Read, Edit, Bash(git:*), Bash(python3:*), Agent
model: sonnet
effort: low
---

1. `/sdlc:check`; do not continue on red.
2. Read `git diff --stat <base_sha>` and `git diff <base_sha from .sdlc/state.json>` once, in one call, end to end; do not re-run it. Delete dead code and stray debug output.
3. `/sdlc:review` on the same range (fan-out per lens, large diffs split by directory; one reviewer, standards+arch, while a timebox runs). Fix BLOCKER and MAJOR findings; list MINOR ones as follow-ups.
4. Run `/simplify` if installed, then `/sdlc:check` again if anything changed.
5. List untested branches in the diff, max 3 lines.
6. In a fleet session, run `/sdlc:why` once over the whole branch here (written to `.sdlc/why.md`), since slices skipped it.
7. The review record is written by the SubagentStop hook when a reviewer finishes, bound to HEAD and the tree; never write it yourself (guard denies it). After fixes are committed, run one reviewer over the fix commits so the `review=require` gate sees this HEAD reviewed.

Output, hard cap 11 lines:
- What changed and why, in two sentences; if a brief-mode diagram exists, say which of its pitfalls you fixed and which you left, and why.
- Two trade-offs you chose and what you gave up.
- What you deliberately did not do.
- `User-visible impact:` the line `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/perf.py" impact` prints, verbatim; for numbers, `/sdlc:run --smoke` first.
- Next steps, max 3.
- Commit message for whatever is still uncommitted, in the record format (`${CLAUDE_PLUGIN_ROOT}/skills/check/references/record.md`): subject under 72 characters, then Assumptions, Design and Pitfalls fixed or deferred. If every slice is already committed, say so instead.
Next: commit, step 7, then `/sdlc:pr open` when a PR is wanted, then `/sdlc:save`.
