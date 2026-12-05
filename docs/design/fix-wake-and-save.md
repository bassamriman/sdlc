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

## Flow: orchestrator busy when an agent messages it

```mermaid
sequenceDiagram
  participant A as agent
  participant W as watcher (every 60s)
  participant O as orchestrator
  A->>O: bus send (wake_now returns False: O busy)
  W->>W: signature changed (unread 0 -> 1)
  W->>O: wake_now -> False (busy), owed = True
  W->>O: next tick: retry wake_now -> True (idle)
  O->>O: reads inbox, unread 1 -> 0
  Note over W: unread-only change wakes nobody: no loop
```

| Pitfall | Where | State |
|---|---|---|
| a busy orchestrator never got the retry: the signature moved once and `last` was set | `watch` | fixed: `owed` retries while unread and the wake had no effect |
| reading the inbox changes the signature | `watch` | fixed: a change that only lowers unread wakes nobody |

## Saved context shape

`skills/save/SKILL.md` and step 6 of `skills/orchestrate/SKILL.md` now say: one fact per line, short bullets, never a running log on one line. Both stay under 30 lines (tested). No flow or state changes.
