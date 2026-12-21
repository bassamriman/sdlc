# sessions-not-restarted: design record

A live fleet session is never restarted just to deliver a message. Evidence (rts-prototype, 2026-12-21, 05:20-05:40 UTC): the
idle orchestrator was restarted 5 times, every base-moved broadcast restarted each idle agent, 4 resumes forked.

## Slice 1: when a session may be restarted

```mermaid
flowchart TD
  W[wake] --> S{state}
  S -->|waiting, absent| N[nothing]
  S -->|busy, stuck| H[nothing: hooks deliver]
  S -->|idle| O{a message unread AND job record quiet over unread_restart_seconds?}
  S -->|stopped| C
  O -->|no| L[live: ring or hooks deliver]
  O -->|yes| C{restart within restart_cooldown_seconds?}
  C -->|yes| D[cooldown]
  C -->|no| R[stop if live, resume, log in restarts.log]
```

- A reason that is no message (deps landed, gate auto, stalled, PR landed) is posted to a live idle agent's bus once per key.
- A process that is gone resumes at once, still once per cooldown. A wake with no key (a human's, a rename's) is not limited.
- `wake --force-restart` stops an idle, busy or stuck session; refused for an agent session and for a process that is gone;
  never one waiting on a human.
- A plain `wake <agent> "text"` to a live session posts the text instead of dropping it.
- `scripts/fleet_delivery.py` holds the rule; the wake entry points moved to `fleet_manual.py` (300-line limit).

| Pitfall | Where | State |
|---|---|---|
| no job record means idle time cannot be proven | `overdue` | restarts nothing, verified by test |
| the job record of an idle session changing without a turn would postpone a restart | `quiet_seconds` | deferred: fails towards not restarting, inferred |

## Slice 2: who rings, and what a ring holds off

```mermaid
sequenceDiagram
  participant S as sending Claude session
  participant F as fleet ledger
  participant R as every live idle recipient
  S->>S: bus.py send, fanout, orchestrate, wake, status report
  S->>F: record "rung" (once per message)
  S->>R: SendMessage
  Note over F: for 180 s no wake of any key stops R
```

The watcher never rings: it has no session to send with, and a ring nobody sends would hold restarts off.

| Pitfall | Where | State |
|---|---|---|
| a later key restarted a session that had just been rung | `attempt_wake` | fixed (`ringing`), verified by test |
| re-ringing one message would renew the grace for ever | `ring` | fixed, verified by test |
| a sender that ignores the ring line, with messages arriving under 180 s apart, postpones the restart | `ringing` | deferred: the messages still deliver by hook, inferred |
| a gate refusal's report rings nobody (it is printed by a denying hook) | `gate_blocked` | deferred: the owner is notified, unread restart covers it, inferred |

## Slice 3: stuck is reported, never stopped

```mermaid
flowchart TD
  T[watcher tick] --> S{busy and job record quiet over stuck_seconds?}
  S -->|yes, first time| O[tell owner: notification, stalls.log, inbox, with the force-restart command]
  S -->|told already| N[nothing]
  O --> H[a human or the orchestrator may run wake --force-restart]
```

| Pitfall | Where | State |
|---|---|---|
| a long silent tool run was stopped mid turn | `attempt_wake` | fixed, verified by test |
| a truly hung session stays until someone acts | `stall` | deferred: the brief asks for that, verified by test |

## Slice 4: a moved base wakes only who must act

```mermaid
sequenceDiagram
  participant O as orchestrate step
  participant B as bus
  participant A as every other agent
  participant P as pr-open agent lacking the base
  O->>B: "base moved" to all, quiet
  Note over A: read at its next command or turn end, no wake, no restart
  O->>P: its own waking message (behind_base)
```

A quiet message is unread like any other; it only never counts as a reason to wake, ring or restart.

| Pitfall | Where | State |
|---|---|---|
| every merge restarted each idle agent | `base_moved` | fixed, verified by test |
| an in-progress agent that is idle hears of the move only at its next turn | `base_moved` | deferred: it reads it before doing anything else, inferred |

## Slice 5: never fork

```mermaid
sequenceDiagram
  participant F as attempt_wake
  participant C as claude
  F->>C: list (live session: keep its pid), claude stop
  loop up to 20 s
    F->>F: old pid dead AND a successful listing shows no live process
  end
  alt not confirmed
    F->>F: not-stopped / unconfirmed, nothing resumed
  else
    F->>C: claude --resume
    C-->>F: "started a copy": stop and remove it, result forked, tell the owner
  end
```

| Pitfall | Where | State |
|---|---|---|
| a failed listing read as "no process", so a live session was resumed into a copy | `confirm_gone` | fixed, verified by test |
| the listing dropped the pid before the process exited | `stop_and_wait` | fixed, verified by test |
| a live process the listing never names with a pid cannot be seen | `confirm_gone` | deferred: the fork is then discarded and reported, inferred |

## Slice 6: the reference says it

`skills/fleet/references/fleet.md` (Wakes lines), the orchestrate skill (run the delivery lines `send` and `orchestrate`
print), README, `fleet.py` usage and CHANGELOG.

Changed assertions of replaced behaviour: `test_fleet_wake.py` (a wake no longer stops a stuck session), `test_sessions_stay.py`
`WakeOnce` and `test_loop_review_fixes.py` (their idle session is now marked overdue). `test_0hermetic.py` puts a failing
`claude` stub on PATH, so no test reaches the real CLI.
Slice 3 also: `test_fleet_stall.py` (a silent busy session is now a stall) and `test_fleet_split.py` (`RECOVERABLE` is gone).

## Review fixes

| Pitfall | Where | State |
|---|---|---|
| a lone run of the new tests could reach the real claude CLI | `tests/test_not_restarted.py` | fixed, verified |
| `force` was a positional boolean | `wake_now`, `attempt_wake` | fixed (keyword-only) |
| an empty listing was asked for twice per poll (the first fix still asked twice; the test now counts the calls) | `confirm_gone` | fixed, verified by test |
| an agent's typed wake text was posted as the orchestrator's or the owner's | `post_text` | fixed, verified by test |
| `env -u SDLC_AGENT_NAME` gets past the `--force-restart` refusal | `force_refusal`, `isolate.py OVERRIDES` | deferred: that variable is self-declared everywhere, `wake` by an agent is never auto-allowed, inferred |
| `state.py status` starts the detached wake before it records its ring | `state.py` | deferred: the wake stops nothing that is not already overdue, inferred |

## Follow-up (item 7): at most one live session per agent

Cause: `launch --run` recorded nothing and `launch_new` trusted only `launched.json`, so `orchestrate` started a second
session beside a running one, in the same worktree. That copy also read the first one's inbox.

```mermaid
flowchart TD
  S[launch, launch_new, up, reset] --> L{sessions listed?}
  L -->|no| N[start nothing]
  L -->|yes| A{live session with this name?}
  A -->|yes| R[start nothing, record it, say its id]
  A -->|no| G[claude --bg, record launched.json and launched_at.json]
  T[orchestrate step] --> D{two live with one name?}
  D -->|yes| K[keep sessions.json's else oldest, stop an idle copy, tell owner once]
```

| Pitfall | Where | State |
|---|---|---|
| a hand launch was invisible to orchestrate | `launch` | fixed, verified by test |
| sync re-pointed `sessions.json` at a newer copy | `session_id` | fixed, verified by test |
| a reset would have rewritten a tree a session still ran in | `reset_run` | fixed, inferred |
| two launches by hand before the first is listed | `refuse_second` | deferred: `claude` lists a new session after a moment, inferred |
| standing triage sessions have their own start path | `fleet_standing_triage.py` | deferred: not agents of the epic, inferred |
| two processes writing `launched.json` at once can lose a name | `record_started` | deferred: the listing guard still refuses a second start, inferred |

Also: the stuck notice is at most once an hour per session, and a change only the watcher saw is posted to the
orchestrator's bus (it no longer restarts an idle orchestrator by itself).

### Review of the follow-up

| Pitfall | Where | State |
|---|---|---|
| the watcher's step marked the orchestrator's messages read, so with no restart they reached nobody | `watch_step` | fixed, verified by test |
| a refused reset had already stopped and removed the session, or removed the other live copy | `reset_run` | fixed, verified by test |
| a stuck notice held back by the hour rule was never sent | `stall_alarms` | fixed, verified by test |
| a copy was reported stopped without the stop succeeding | `one_each` | fixed, inferred |
