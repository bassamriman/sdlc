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

## Reading the rows

Every row also carries the plugin commit (`sha`), read from git's files.

| What | Rule |
|---|---|
| scan rules | a fixed id per rule (`long-function`, `bare-except`, ...), never the message text |
| hook latency | rows carry `how` (`process` includes interpreter start-up, `dispatch` does not); versions are compared within the newest row's `how` |

## Pitfalls

| Hazard | Where | Status |
|---|---|---|
| a finding's rule name changed with the function it named | scripts/scan.py rule_name() | fixed, verified |
| in-process hook times compared with whole-process times read as a speed-up | scripts/reflect.py timing() | fixed, verified |
| scan and hook rows written before this change keep their old names and have no `how` | usage.jsonl | accepted, old rows are never rewritten |
