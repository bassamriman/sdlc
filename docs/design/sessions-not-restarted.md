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

Changed assertions of replaced behaviour: `test_fleet_wake.py` (a wake no longer stops a stuck session), `test_sessions_stay.py`
`WakeOnce` and `test_loop_review_fixes.py` (their idle session is now marked overdue). `test_0hermetic.py` puts a failing
`claude` stub on PATH, so no test reaches the real CLI.
