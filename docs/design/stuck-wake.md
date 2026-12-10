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
