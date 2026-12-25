# One step at a time, gates that hold, and a page that explains itself

Status: done.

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
start, an agent whose new session has no row counts as live, for `launch`, `up` and every wake as for a step. Rows of
earlier sessions stay listed, so only a row that started around that time or later counts; a new one with no process is gone
and may be started again. Only a start by the fleet stamps the time; a session found already running does not, and `rename`
clears the stamp. `reset` clears the record. Each start is recorded as soon as it returns, and every start under the
lock has a 120 second limit, after which it counts as started.

The merge sweep asks GitHub and starts nothing, so it runs before the step takes the lock. Fetching the base for open PRs
is still inside it: a slow remote can make another step or a typed command meet `step_held`.

`reset` and `rename` stop a session and start it later, so with `--run` they take the lock before the stop: a held lock
refuses them with nothing changed. The other callers that stop and then start (`wake`, a forced restart, the duplicate check)
already run inside it; `retire` and `pause` only stop. `reset`'s `claude rm` and its two git
commands then have a 60 second limit each, and a step that meets it reports `step_held`. A switch that hits its limit stops
the reset before the relaunch and pauses the agent; the work is already on the backup branch.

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
  works, the message was read, or the agent started. When `launch` is `auto` again the watcher runs a step for what was held.
- The gates are read again before each automatic start and wake, not once per step.
- The orchestrator's own held wake stops the fleet, so the owner is also alarmed, once for as long as it is held. The alarm
  goes to the log and the desktop (`log_for_owner`), not to the orchestrator's bus, where it would be one more message.

## Notes on the page that stay true

The "untrusted folder" and "launch refused" lines come from files only a step rewrites. The page now drops them when no
agent is waiting to start, and a disk cap refusal when there is room again.

## Merges with no agent

`fleet.json` may spell one repository two ways (a URL, and a local checkout of it). Each spelling got its own store, so the
same GitHub repository was swept once per store, and each sweep knew only its own agents' branches. The first one to look
wrote the row, with no agent for everybody else's branch, and a written row was never looked at again.

```mermaid
flowchart LR
    subgraph before
    F1[fleet.json] --> S1[store by URL] --> G1[GitHub repo]
    F1 --> S2[store by path] --> G1
    end
    subgraph after
    F2[fleet.json] --> M[one source per GitHub repo, all branches] --> G2[GitHub repo]
    end
```

`merges.sources` now groups by the GitHub repository it sweeps. A row without an agent gets one when a later answer names
it. The ledger records which sources were swept this way (`named`), so each is asked once more even if its base has not
moved, which repairs the rows already there.

When there is no ledger at all, the watcher sweeps after its tick, so the page does not wait for something to move.

## Why an agent is blocked

"Who does what" shows, beside a blocked agent, the first line of its saved reason: the rest of its `**Status**` line, else a
`**Reason**` or `**Blocked**` line, else its first open question. It is at most 100 characters, with markup and then links
removed, so nothing on the line is clickable or set as a command. It is still the agent's own words after `reason:`, and words
can name a command: the owner reads them as a claim, not as the plugin's instruction. It says it waits on the owner, the orchestrator or another agent only when the text says so in those words
("waits for", "needs", "blocked on"). With nothing saved it says "reason not saved". A block at a gate already has its own
line under "Waits on you".

`state.py status blocked` saves no reason, so such an agent shows its first open question or "reason not saved".

## Pitfalls

| hazard | where | state |
|---|---|---|
| two steps start one agent twice | `fleet_waves.orchestrate` | fixed, verified by two processes |
| a wake resumes the session a new start replaces | `fleet_single.record_started` | fixed, verified |
| the watcher starts and wakes under an `ask` gate | `fleet_waves.start_ready`, `answer` | fixed, verified |
| one repository swept once per spelling | `merges.sources` | fixed, verified |
| saved text puts a link or markup on the page | `fleet_status.blocked_note` | fixed, verified |
| saved text names a command in plain words | `fleet_status.blocked_note` | accepted: it is shown as the agent's words |
| an earlier session's row ends the wait for a new one | `fleet_single.just_started` | fixed, verified |
| a hung `claude --bg` holds the lock for good | `fleet_single.start` | fixed, verified |
| a held launch is never run once the gate is `auto` | `fleet_watch.watch_tick` | fixed, verified |
| `rename` stops a session, then cannot take the lock to wake it | `fleet_lifecycle.rename` | fixed, verified |
| a detached wake reads the gate, then waits for the lock | `fleet_manual.wake` | deferred: a window of at most the wait, inferred |
| a status line "blocked - why" is not read as blocked by the waves | `fleet_core.read_status` | deferred: not this agent's file, inferred from the code |
| a wake typed while a step holds the lock says the agent is live | `fleet_manual.wake` | deferred: wording only, inferred |
| refusing a second start marks the running session as just started, holding its wakes | `fleet_single.refuse_second` | fixed, verified |
| a gate set between two starts drops the rest from the held list | `fleet_waves.start_ready` | fixed, verified |
| a hung `claude rm` in `rename` holds the lock | `fleet_lifecycle.rename_run` | fixed, verified |
