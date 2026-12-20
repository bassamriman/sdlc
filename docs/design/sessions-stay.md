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
