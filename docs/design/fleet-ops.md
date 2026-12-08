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
| a step that keeps failing was retried every minute and never woke the orchestrator | `watch_step` | fixed, verified by test |
| a guarded loop would outlive a deleted fleet root | `watch` | fixed, verified by test |
| a recycled pid reads as a live watcher | `watcher_alive` | deferred: same check as before, rare, inferred |
| two `orchestrate --run` at once can start two watchers | `start_watch` | deferred: only the orchestrator and the watcher call it, inferred |

## Flow: a message to a busy agent (item 26)

```mermaid
sequenceDiagram
  participant O as orchestrator
  participant A as agent (one long turn)
  participant H as PostToolUse(Bash): bus.py deliver
  O->>A: bus send (wake has no effect: busy)
  A->>H: its next Bash command ends
  H->>A: additionalContext with unread lines, cursor advanced
  Note over H: silent when none, or when the call is a subagent's
```

| Pitfall | Where | State |
|---|---|---|
| second-resolution timestamps lost a message sent in the same second as the last one read | `bus.send`, `bus.inbox` | fixed, verified by test |
| a concurrent reader could see a truncated cursor and replay history | `bus.inbox` | fixed: swapped in with `os.replace`, verified by test |
| a subagent's Bash call would consume the agent's messages | `bus.deliver` | fixed on `agent_id`, verified by test; the field name is from the hook input contract, inferred |
| a Bash command that fails does not fire PostToolUse | hooks.json | deferred: the next successful command delivers, inferred |
| two senders appending in one microsecond window can still pass the cursor | `bus.inbox` | deferred: needs per-sender cursors, inferred |

## State: pause (item 27)

```mermaid
stateDiagram-v2
  active --> held: fleet.py pause (busy session told on the bus)
  held --> active: fleet.py resume
  note right of held
    not woken: orchestrate, broadcast, message, wake
    not launched or reset
    stop gate lets the turn end
  end note
```

| Pitfall | Where | State |
|---|---|---|
| the stop gate would keep a paused agent working | `stopgate.paused` | fixed, verified by test |
| a wake path that forgets the hold | `wake_now` refuses held names, the one place every wake passes | fixed, verified by test |
| a busy agent keeps going until it reads the message | `pause` | deferred: killing a session can lose work |
| a hand-edited, unparsable held.json reads as nobody held | `held` | deferred: written atomically, same rule as retired.json, inferred |

## API: `fleet.py agents` (item 24)

Prints `AGENT STATUS SESSION TITLE PR`, one line per agent plus the orchestrator; `view` prints it before `claude agents --cwd <root>`.

```mermaid
flowchart LR
  L[claude agents --json, listed once] --> R[agent_row]
  I[orchestrator/sessions.json] --> R
  C[context.md and state.json] --> R
  R --> T[table]
```

| Pitfall | Where | State |
|---|---|---|
| one `claude agents` call per cell made a slow table | `agents_table` | fixed: one listing, verified by test |
| a retitled session with an empty id cache reads as absent | `session_id` | deferred: nothing can rename a session; the id is cached on the first lookup by name, inferred |

## Flow: fleet-wide check slots (item 25)

```mermaid
sequenceDiagram
  participant A as agent: check.py
  participant S as root/.sdlc/slots/0..N-1.lock
  A->>S: flock one slot, non-blocking
  alt all busy
    A->>A: print WAIT, retry every second
  end
  A->>A: run test, typecheck, lint
  A->>S: close releases (also when the process dies)
```

| Pitfall | Where | State |
|---|---|---|
| a check run by the gate's own tests would wait on its parent forever | `check_slot` | fixed: `SDLC_CHECK_SLOT_HELD` is inherited, verified by test |
| a mistyped `check_slots` silently meaning unlimited | `slot_limit` | fixed: means 1, verified by test |
| a waiting check can pass the Bash tool's timeout | check skill | deferred: documented, no queue |
| waiters are not served in order | `check_slot` | deferred: fairness is out of scope |

## Deferred after review

| Pitfall | Where | State |
|---|---|---|
| `bus.py deliver` re-reads every outbox after each command, so cost grows with message history | `bus.inbox` | deferred: a per-sender cursor is its own change; outside a fleet the hook starts no Python |
| `orchestrate` and `start_watch` take no lock against a concurrent run | `launch_new`, `start_watch` | deferred: predates this branch |
| `status` reads cached session ids, `agents` looks them up live, so the two can differ | `status_report`, `agents_table` | deferred: merging the two reports changes `status` output |
