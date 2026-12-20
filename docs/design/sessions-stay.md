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
| the sender ignores the SendMessage line, or the message is held | `fleet_wakes.ring` | fixed: the watcher retries owed wakes (slice 5), verified by test |

## Slice 4: a merged PR reads as done
A blocked or in-progress agent reads as done when its own PR (hook record or `**PR**` line) merged and its clone holds
nothing newer: no changed or new file, and HEAD inside `origin/<base>` or the PR's head.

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

## Slice 5: owed wakes, alarms, resting

```mermaid
sequenceDiagram
  participant W as watcher (60 s)
  participant L as ledger
  participant A as agent or orchestrator
  W->>L: every running and done agent's reasons
  alt key unused (busy last time, or ring older than 180 s)
    W->>A: wake
  else used
    L-->>W: no-op
  end
  W->>W: waiting on a human over 10 min, orchestrator included: tell the owner
```

A done agent that never saved done is woken once to run `/sdlc:pr done`. A session with no process shows as `resting`.

| Pitfall | Where | State |
|---|---|---|
| a crash and Claude Code retiring an idle session look alike | `agent_row` | deferred: both resume on the next wake, deaths are in telemetry, inferred |
| the watcher calls `gh` for pr-open agents more often | `retry_owed` | deferred: once a minute per such agent, inferred |

## Upstream ask to Claude Code
1. **Send text to an idle background session from the shell** (`claude send <id> "<text>"`), starting a turn in the same process.
2. Failing that, **resume in place**: `claude --resume <id> --bg` on a live idle session continues it instead of forking a copy.
3. Keep a retired idle session listed with its name, marked as resting, and tell a hook when the daemon retires it.

Why: today a script can only stop and resume, which drops whatever the process held; `SendMessage` works but needs a Claude
session to call it and the receiver can hold or refuse it.

## Review fixes

| Pitfall | Where | State |
|---|---|---|
| an uncommitted new file of follow-up work read as done | `nothing_newer` | fixed, verified by test |
| a paused or retired agent was reached by SendMessage | `ring` | fixed, verified by test |
| two processes writing one ledger lost a key | `record` | fixed with a write lock, inferred |
| follow-up work with no file changed yet, and an old **PR** line, reads as done | `nothing_newer` | deferred: `/sdlc:save` rewrites the line, inferred |
| "sent" means the resume exited 0, not that the message was read | `attempt_wake` | deferred: the message stays unread on the bus, inferred |

## Merge of main (PR 20)
`orchestrate` keeps both behaviours: it reports `untrusted` clones and prunes stray copies only. `landed` and `pr_merged` moved to
`fleet_core.py` to keep each module under 300 lines.

## Orchestrator review and merge of storage

```mermaid
stateDiagram-v2
  [*] --> sent: resume exited 0
  sent --> sent: reason holds, no process, 15 min doubling to 2 h
  sent --> owner_told: third try
  owner_told --> sent: keeps retrying at the cap
```

- `retire` treats a session waiting on a human like a busy one.
- An agent whose worktree storage cleaned away reads as saved done, is never resumed or rung, and `wake` and `send` name
  `fleet.py reset`. `reap` keeps a worktree while its agent has unread messages.
- `fleet_state.py` holds the saved line, the cleaned check and `landed`.

| Pitfall | Where | State |
|---|---|---|
| a resume into a usage limit spent the key for ever | `_used` | fixed, verified by test |
| retire stopped a session under an attached human | `keep_reasons` | fixed, verified by test |
| a wake resumed in a deleted folder | `attempt_wake` | fixed, verified by test |
| a resumed turn that dies after its hook read the messages leaves no unread key; only an in-progress agent is retried, through `stalled` | `wake_reasons` | deferred: needs delivery acknowledged after the turn, inferred |
