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
