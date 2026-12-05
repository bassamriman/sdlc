# improve-fleet: design record

## Flow: orchestrate launch and status

```mermaid
sequenceDiagram
  participant O as orchestrate
  participant L as launched.json
  participant S as session_state
  participant A as agent clone
  O->>S: session of each READY agent
  O->>L: read recorded names
  Note over O: launch if never recorded, or recorded but session absent and status not-started
  O->>A: claude --bg (only with --run)
  A-->>O: exit code
  Note over O,L: record the name only when run and exit 0 (was: always, even on a dry run)
  O->>A: read_status: context.md status, state.json pr_url
  Note over A: pr_url with in-progress or not-started reads as pr-open (was: only after the agent saved)
```

## Flow: messages

```mermaid
sequenceDiagram
  participant S as sender bus.py send
  participant R as recipient session
  S->>S: append to own outbox
  S-->>R: fleet.py wake (detached)
  R->>R: nudge hook prints and marks unread on the next prompt
  Note over S,R: no SendMessage doorbell (removed); the launch prompt no longer says to run bus.py inbox
```

## Pitfalls

| Hazard | Where | Status | Evidence |
|---|---|---|---|
| watcher leaked when orchestrator folder missing | fleet.py start_watch | fixed | verified, test WatchStart |
| dry run or failed launch blocks agent forever | fleet.py launch_new | fixed | verified, test LaunchedRecord |
| open PR keeps dependants blocked | fleet.py read_status | fixed | verified, test PrOpenFromState |
| skills/load tells agents to run bus.py inbox | skills/load/SKILL.md | deferred, not owned | verified |
