# fix-wake-and-save: design record

## State: agent status from read_status

```mermaid
stateDiagram-v2
  [*] --> in_progress: saved context
  in_progress --> pr_open: hook wrote state.json pr_url (and no merged marker for it)
  pr_open --> done: GitHub says the PR merged (now also for a lifted pr-open; was: only a saved pr-open)
  done --> [*]
```

A done agent leaves `active()`, so broadcasts no longer wake it. `fleet.py status` prints `session.agent` beside the session's own title, mapped by id from `orchestrator/sessions.json`.

| Pitfall | Where | State |
|---|---|---|
| stale merged pr_url never lifts a working agent | `_merged_marker` in `read_status` | kept, tested |
| a lifted pr-open now calls `gh` on every status read until the merge is cached | `merged_on_github` | deferred: positive answers are cached in `.sdlc/merged`; a gh failure reads as not merged (fails closed to pr-open) |
