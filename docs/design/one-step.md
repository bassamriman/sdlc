# One step at a time, gates that hold, and a page that explains itself

Status: in progress (slice 1 of 3).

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

**Not covered.** `reset` stops the old session before it takes the lock at its relaunch. Standing agents start their
sessions from their own poller.
