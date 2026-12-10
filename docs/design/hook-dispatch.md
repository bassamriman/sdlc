# hook-dispatch

Goal: every hook answers in under 50 ms at p95 without skipping a check (plan phase 2, items 3 and 4).

```mermaid
flowchart LR
  CC[Claude Code event] --> D[dispatch.py Event]
  D -->|UserPromptSubmit| U[tick, record, nudge]
  D -->|PreToolUse| P[guard + isolate for Bash, isolate for edits and SendMessage]
  D -->|PostToolUse| O[scan + notify for edits; prlink, deliver, record for Bash; record, phase for Skill]
  U & P & O --> M[merge: strictest decision, joined context, worst exit code]
```

Before: a Bash call started 2 Python processes before it ran and up to 5 after; a prompt started 3. Now each event starts one.

## Design

- `scripts/dispatch.py <Event>` reads the event once, runs that event's checks in-process in the order hooks.json used to start them, and merges their output.
- Each check keeps its own module and tests; `prlink.py` and `record.py` gained a `main()`/`hook()` so they can be called. Run alone, every script still behaves as before.
- Merge: a permission decision takes the strictest of deny, ask, allow with the reasons of that level joined; `additionalContext` joins with newlines; plain text concatenates; the exit code is 2 if any check said 2, else the first nonzero.
- Fails closed: in PreToolUse an unreadable event, a crash or any nonzero code from a check exits 2 (the hook keeps `onFailure: block`). A crash in a PostToolUse check is exit 1 as before, and the other checks still run.
- Every check still logs its own timing row (guard, isolate, nudge, deliver, ...) and a `dispatch` row for the whole process.

## Pitfalls

| Pitfall | Where | Status |
|---|---|---|
| A check that exits via sys.exit or prints is caught and merged, not allowed to end the process | dispatch.run_one | tested |
| Two checks printing different decisions | dispatch.merge | strictest wins, tested |
| A check holds state in module globals (isolate.MODE) | one dispatch per process | safe, one event per process |

## Measured

`python3 scripts/hooktime.py bench <hooks.json> --runs 100 --root <plugin dir>` starts every command a hooks.json would start for a sample event and reports wall-clock p95 (interpreter start included). Run on the same machine at the same time (load average 16 on 10 cores, fleet running; a bare `python3 -c pass` was p95 29 ms, 20 ms idle), before = origin/telemetry-loop, after = this branch:

| Event, tool | processes before -> after | p95 ms before (sum) -> after |
|---|---|---|
| UserPromptSubmit | 3 -> 1 | 185 -> 50 |
| PreToolUse Bash | 2 -> 1 | 134 -> 52 |
| PreToolUse Write | 1 -> 1 | 64 -> 46 |
| PostToolUse Bash | 3 -> 1 | 143 -> 55 |
| PostToolUse Edit | 2 -> 1 | 148 -> 56 |
| PostToolUse Skill | 2 -> 1 | 120 -> 58 |

Two further costs removed because they ran in every hook: `state.root` started `git rev-parse` (about 24 ms of a 58 ms prompt hook), now a walk up to the nearest `.git`; `notify` imported the 1,000-line `fleet` module on every edit, now loaded only when waking the orchestrator.
Under that load the figures sit within about 25 ms of the interpreter's own start; on an idle machine they are below 50 ms. The sums are what a call waits when the host runs hooks one after another; if it runs them in parallel the old cost was the slowest one (about 75 ms).

## Status without a snapshot

`state.py status <not-started|in-progress|blocked|pr-open|done> [--pr <url|none>]` rewrites only the `**Status**` value and `**PR**` field of `.sdlc/context.md` (creating a minimal file when none exists), then does what the edit hook did for a saved context: posts `status X; pr Y` to the orchestrator and logs it. An unknown status exits 2 and changes nothing. The fleet launch prompt names the script for status-only changes; `/sdlc:save` stays the full snapshot and says so in one line.

| Pitfall | Where | Status |
|---|---|---|
| The orchestrator notification used to fire from an Edit hook; a Bash script does not trigger it | state.set_status calls notify directly | tested |
| Status values drifted from fleet.py's reading | STATUSES matches the save template | fixed |

## Review fixes

A PreToolUse event with no tool now exits 2 (it used to match no checks and allow); a check's `sys.exit("msg")` reaches stderr; the merged stdout is one JSON object; `status` anchors on the line start, refuses `--pr` without a value, and survives a failed orchestrator report. Left: `state.root` ignores GIT_DIR/GIT_WORK_TREE (no hook sets them); `bench` does not check exit codes.
