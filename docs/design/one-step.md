# One step at a time, gates that hold, and a page that explains itself

Status: in progress (slice 2 of 3).

## One step at a time

The watcher's step and the orchestrator's step can run in the same second. Both then read that an agent has no session, and
both start one.

**Decision.** One lock per fleet, `orchestrator/step.lock`, taken with `fcntl.flock` (`fleet_single.step`). The system
gives it up when its process dies, so a crash blocks nothing. Python opens files close-on-exec, so no started session or
watcher inherits it. A process that already holds it takes it again, because a step calls the functions that take it.

| who | takes it | when another holds it past the wait |
|---|---|---|
| `orchestrate --run` (orchestrator's step and watcher's step) | around the whole step | reports `step_held`, exit 0, starts and wakes nobody |
| the watcher, after `step_held` | | keeps the change and looks again at its next tick |
| `launch`, `relaunch` | around the listing check, the start and the record | says another step is running, exit 5 |
| `up` | around the whole call | `{"orchestrator": "step_held"}` |
| every wake (`fleet_wakes.lock`) | around the per-agent lock | not woken, said on stderr; the watcher owes it and retries |

The wait is 30 seconds, `step_wait_seconds` in fleet.json.

**A session not listed yet.** `claude agents` may not list a session for a moment after it starts. For five minutes after a
start, an agent with no row in the list counts as live, for `launch` and `up` as for a step. One that is listed and has no
process is gone and may be started again, and `reset` clears the record. A new start also drops the cached id of the session
it replaces, so no wake resumes that one while the new one is not listed.

`reset` holds the lock from the stop of the old session to the start of the new one; its `claude rm` and its two git
commands then have a 60 second limit each, and a step that meets it reports `step_held`.

```mermaid
sequenceDiagram
    participant A as step A
    participant L as step.lock
    participant B as step B
    participant C as claude
    A->>L: flock
    B->>L: flock (held, waits up to 30 s)
    A->>C: list, start
    A->>L: release
    B->>L: flock
    B->>C: list
    Note over B: a session started a moment ago counts as live
    B->>L: release
```

**Not covered.** Standing agents start their sessions from their own poller, outside this lock. None can share a name with
a session a step starts: a standing name that an epic agent or the orchestrator has is refused.

## Gates that bind every caller

`launch` and `wake` are gates. The guard asks when the orchestrator types a fleet command, but the fleet also starts and
wakes by itself. Those callers now read the gates as they are now.

| caller | launch auto | launch ask | wake auto | wake ask |
|---|---|---|---|---|
| watcher's step and its retries | starts | starts nobody, lists each | wakes | wakes nobody (the orchestrator included), lists each |
| `orchestrate --run` | starts | same as the watcher | wakes | same as the watcher |
| the fleet's own detached wake (`wake --once`, `fanout-wake`) | | | wakes | wakes nobody |
| typed `launch`, `relaunch`, `reset`, `up`, `wake`, `fanout`, `rename` | unchanged | unchanged | unchanged | unchanged |

- **`wake: ask` does not mean that no session ever starts a turn.** It holds the stop and resume of a session. A message on
  the bus is still delivered, and the line that asks a session to hand it to a live idle one with SendMessage stays under
  the `message` gate.
- **There is no `off` value for `launch` or `wake`.** A typed `off` parses as `ask`, as before.
- A step's held starts and wakes are kept in `orchestrator/held_back.json` and returned as `held_back`. The status page
  lists each under "Waits on you" with its command, and drops it once it is no longer so: the gate is `auto`, the session
  works, the message was read, or the agent started.
- The orchestrator's own held wake stops the fleet, so the owner is also alarmed, once for as long as it is held. The alarm
  goes to the log and the desktop (`log_for_owner`), not to the orchestrator's bus, where it would be one more message.

## Notes on the page that stay true

The "untrusted folder" and "launch refused" lines come from files only a step rewrites. The page now drops them when no
agent is waiting to start, and a disk cap refusal when there is room again.
