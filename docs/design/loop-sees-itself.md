# loop-sees-itself

Goal: the plugin records what its own loop did, so reflect can judge it (round 6 plan, phase 5). Every new row is local,
opt-in like the rest, and carries agent, epic, plugin version and commit. No command text, file content or message body is logged.

## Feedback closing

```mermaid
stateDiagram-v2
  [*] --> open: record.py feedback
  open --> resolved: record.py resolve id --by PR (pr done, orchestrate finish)
  resolved --> resolved: a second resolve writes nothing
```

A design doc that answers feedback cites it on a `Feedback: <id>` line; that line is what the two skills read.
