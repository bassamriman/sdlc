# sessions-stay: design record

Round 6 phase 3: fleet sessions stay alive and visible. Builds on the `fully-auto` branch.

## Slice 1: messages before the turn ends
`stopgate.py` blocks Stop while the session has unread bus messages, orchestrator, paused and done agents included, and puts
the messages in the block reason. Reading advances the cursor, so one delivery per message and no loop. A busy session
therefore gets its messages without being stopped and resumed.

```mermaid
flowchart TD
  S[Stop] --> U{unread messages?}
  U -->|yes| B[block: the messages]
  U -->|no| P{agent, not paused, in-progress plan, commit since last nudge?}
  P -->|yes| N[block: continue the plan]
  P -->|no| E[turn ends]
```

## Slice 2: retire keeps the session
`retire` never runs `claude rm`. It stops the process; the session stays listed and the fleet table marks it `(retired)`.
`orchestrate` prunes only stray copies; `prune --done` alone removes finished sessions.

```mermaid
stateDiagram-v2
  running --> saved_done: /sdlc:pr done saves Status done
  saved_done --> retired: retire (refused while unread, busy or not saved done, --force overrides)
  retired --> removed: prune --done (saved done, nothing unread)
  note right of retired: stopped, listed, never woken
```

| Pitfall | Where | State |
|---|---|---|
| "done" inferred from GitHub removed a session before the agent ran `/sdlc:pr done` | `keep_reasons`, `wrapped` | fixed: the agent's own saved line, verified by test |
| a self-retiring agent is busy by definition | `keep_reasons` | fixed: busy not checked for itself, verified by test |
| a message lands between the check and the stop | `retire` | deferred: it stays unread on disk and `prune --done` keeps the session, inferred |
