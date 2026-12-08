# fleet-ops: design record

Round 3 of the self-improve proposal, items 24 to 28.

## Flow: the merge watcher (item 28)

```mermaid
sequenceDiagram
  participant O as orchestrate --run / up --run
  participant W as watcher (every 60s)
  participant L as orchestrator/watch.log
  O->>W: start when watch.pid is dead and the epic is not done
  loop each poll
    W->>W: watch_tick: signature, orchestrate, wake
    W--xL: on an exception, log the traceback and poll again
  end
  W->>W: exit when the epic is done or fleet.json is gone
```

`status` reports `watcher: alive|dead`.

| Pitfall | Where | State |
|---|---|---|
| one bad read or hung command killed the watcher for good | `watch` | fixed, verified by test |
| a guarded loop would outlive a deleted fleet root | `watch` | fixed, verified by test |
| a recycled pid reads as a live watcher | `watcher_alive` | deferred: same check as before, rare, inferred |
| two `orchestrate --run` at once can start two watchers | `start_watch` | deferred: only the orchestrator and the watcher call it, inferred |
