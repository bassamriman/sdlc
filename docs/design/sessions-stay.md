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

## Slice 3: one wake per reason
`fleet_wakes.py` holds a per-agent lock and a ledger of reason keys. A wake whose keys are all used is a no-op.
`bus.py send` and the status hook first ask the sending session to deliver with `SendMessage`; stop-and-resume is the fallback.

```mermaid
sequenceDiagram
  participant S as sending session
  participant F as fleet.py wake --once
  participant R as idle recipient
  S->>S: bus.py send, key recorded as rung
  S->>R: SendMessage (new turn, no stop)
  S->>F: detached wake
  F-->>F: rung under 180 s: no-op
  Note over F,R: still unread after 180 s: stop, resume (once per key)
```

Observed live on 2026-12-20: `SendMessage` from this session to the idle `sdlc/sdlc-self-improve/orchestrator` started a turn and it
replied; its process id was the same before and after.

| Pitfall | Where | State |
|---|---|---|
| a waiting session was stopped, dropping its prompt | `session_state` | fixed, verified by test |
| the sender ignores the SendMessage line, or the message is held | `fleet_wakes.ring` | deferred: the fallback needs a later wake; the watcher retry for it is not built yet |

## Slice 4: a merged PR reads as done
A blocked or in-progress agent reads as done when its own PR (hook record or `**PR**` line) merged and its clone holds
nothing newer: no tracked change, and HEAD inside `origin/<base>` or the PR's head.

```mermaid
flowchart TD
  S[saved blocked or in-progress] --> P{own PR merged?}
  P -->|no| K[keep saved status]
  P -->|yes| N{tracked change, or commit beyond base and PR head?}
  N -->|yes| K
  N -->|no| D[done]
```

| Pitfall | Where | State |
|---|---|---|
| a dependency's URL in context.md marked a working agent done | `own_pr` | fixed, verified by test |
| follow-up work after a merge read as done | `nothing_newer` | fixed, verified by test |
