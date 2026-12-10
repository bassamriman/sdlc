# stuck-wake

## State: session as seen by `fleet.py wake`

```mermaid
stateDiagram-v2
    [*] --> busy: listed busy, job record changed within stuck_seconds
    busy --> stuck: no job output for stuck_seconds (default 600)
    stuck --> stopped: claude stop, wait for the process
    stopped --> busy: claude --resume same id --bg
    idle --> stopped: stop_and_wait
```

## Pitfalls

| Hazard | Where | Status |
|---|---|---|
| A long silent tool run past `stuck_seconds` is stopped and resumed | scripts/fleet.py quiet_seconds | deferred: configurable, inferred |
| Job record location (`~/.claude/jobs/<id>`) is a Claude internal; an absent record means never stuck (fails safe to busy) | scripts/fleet.py quiet_seconds | verified |

## Flow: stall alarm

```mermaid
sequenceDiagram
    participant W as fleet.py watch (every 60 s)
    participant C as claude agents --json
    participant O as owner
    W->>C: list sessions
    C-->>W: row status=waiting, waitingFor
    W->>W: job record quiet over 600 s and not yet told (stalls.json)
    W->>O: desktop notification, stalls.log, orchestrator inbox: names the session to open
    Note over W,O: same sessionId plus waitingFor is told once; a list failure tells nobody
```

| Hazard | Where | Status |
|---|---|---|
| osascript absent (Linux): only log and inbox | scripts/fleet.py tell_owner | deferred: no portable notifier |

## Flow: `fleet.py up --name <epic>`

`main` -> `epic_name(args)` (`--name X`, `--name=X`, else first bare word) -> `bootstrap(root, name)` validates `[\w.-]+` and writes `fleet.json`. A missing value after `--name` gives no name (folder name is used).

## Verified items (feedback 11-20, 12-05)

| Item | Finding | Change | Status |
|---|---|---|---|
| launching a new agent kills open sessions | launch_new only runs the agent's own `claude --bg`; the only kill path is `prune` (every orchestrate step), which skipped busy rows but not rows waiting on a human | prune also skips `status: waiting` (scripts/fleet.py prune_victims) | fixed, verified by test; the original report could not be reproduced beyond this |
| hook denial blocks the chained command with its `git add` | inherent: PreToolUse denies the call before any part runs | denial now says nothing ran and to run the add alone (scripts/guard.py `_main`); the gate itself is unchanged | fixed (message), verified |
| epic done while a follow-up PR is open | agent status `done` from context.md was never rechecked once the hook recorded a new PR | `read_status`: done plus a hooked, unmerged PR reads pr-open | fixed, verified |

```mermaid
stateDiagram-v2
    done --> pr_open: hook records a new PR that is not merged
    pr_open --> done: that PR merges
```

Hazard: gh failing reads a done agent as pr-open until gh answers (epic not finished early: fails safe), inferred.

## Review fixes

- done reverts to pr-open only when the follow-up PR is OPEN (`pr_is_open`); closed, merged or a gh failure leave it done.
- Broadcasts and the orchestrator nudge keep `WAKEABLE` (idle, stopped); only targeted wakes (`wake_waiting`, `wake`) use `RECOVERABLE` and so stop a stuck session.
- Empty session listing: stall_alarms returns early without touching stalls.json; osascript has a 10 s timeout; a row with no id has no quiet time.

After rebasing onto publish, the launch test checks only that no `claude stop` or `claude rm` runs (other agents added git calls to launch).
