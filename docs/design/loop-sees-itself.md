# loop-sees-itself

Goal: the plugin records what its own loop did, so reflect can judge it (round 6 plan, phase 5). Every new row is local,
opt-in like the rest, and carries agent, epic, plugin version and commit. No command text, file content or message body is logged.

## Entities

```mermaid
erDiagram
  ROW {
    string ts
    string v
    string sha
    string agent
    string epic
  }
  ROW ||--o| DECISION : "kind=decision: hook, decision, reason up to 160"
  ROW ||--o| DEATH : "kind=death: error type"
  ROW ||--o| SESSION_END : "kind=session_end: reason"
  ROW ||--o| DENIAL : "kind=denial: tool, sig, outcome, policy"
  ROW ||--o| WAKE : "kind=wake: result"
  ROW ||--o| CHECK : "kind=check: definition hash, steps, green"
  ROW ||--o| MERGE : "kind=merge: url, merged_at, minutes"
```

## Flow

```mermaid
sequenceDiagram
  participant CC as Claude Code
  participant D as dispatch.py
  participant R as record.py
  participant F as fleet code
  participant GH as gh
  participant L as usage.jsonl
  CC->>D: PreToolUse
  D->>L: decision (only deny, ask, allow or exit 2)
  CC->>R: StopFailure, SessionEnd, PermissionDenied
  R->>L: death, session_end, denial
  F->>L: wake (sent, held, busy, absent, no-command, not-stopped, forked, failed)
  F->>L: check (check.py run_checks)
  F->>GH: orchestrate: pr view of each done agent not yet noted (ledger locked)
  alt MERGED
    F->>L: merge once per url (orchestrator/merges.json)
  else CLOSED
    F->>F: url noted, no row
  else open or gh failed
    F-->>F: nothing written, asked again next step
  end
```

## Feedback closing

```mermaid
stateDiagram-v2
  [*] --> open: record.py feedback
  open --> resolved: record.py resolve id --by PR (pr done, orchestrate finish)
  resolved --> resolved: a second resolve writes nothing
```

A design doc that answers feedback cites it on a `Feedback: <id>` line; that line is what the two skills read.

## Reading the rows

| What | Rule |
|---|---|
| fleet prompts | `Fleet:`, orchestrator, launch and the scheduled ticks (`Fleet hourly tick`, `Fleet tick`, `Merge check`) are `by: fleet` |
| grouping | `fleets` and `mission` key on `epic/agent`; a session outside a fleet keys on its folder; `--fleet` takes an epic or a folder |
| merged PRs | `merge` rows first (GitHub's times); `pr done` runs count only what no merge row covers |
| scan rules | a fixed id per rule (`long-function`, `bare-except`, ...), never the message text |
| hook latency | rows carry `how` (`process` includes interpreter start-up, `dispatch` does not); versions are compared within the newest row's `how` |

## Pitfalls

| Hazard | Where | Status |
|---|---|---|
| a log that cannot be written changes a gate's answer or a wake | scripts/events.py row() | fixed, verified (never raises) |
| a reason or signature leaks a secret from a command | scripts/events.py decision(), lifecycle() | fixed, verified by test; paths are cut or replaced in reasons |
| a finding's rule name changed with the function it named | scripts/scan.py rule_name() | fixed, verified |
| in-process hook times compared with whole-process times read as a speed-up | scripts/reflect.py timing() | fixed, verified |
| the Claude Code payloads of StopFailure and PermissionDenied come from its docs, not from a captured event | scripts/events.py lifecycle() | inferred; every field read has a default |
| PermissionDenied wording that names no verdict or "unavailable" is counted as a verdict | scripts/events.py classify_denial() | deferred, no other wording is documented |
| scan and hook rows written before this change keep their old names and have no `how` | usage.jsonl | accepted, old rows are never rewritten |
| every orchestrate step asked GitHub again about a closed PR | scripts/merges.py note() | fixed, verified |
| a failing merge log aborted the orchestrate step | scripts/fleet_waves.py log_merges() | fixed |
| the decision row was billed to the gate's latency | scripts/dispatch.py dispatch() | fixed |
