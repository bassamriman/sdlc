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
