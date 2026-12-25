# false-wakes: design record

Round 7: the fleet speaks only when there is something to say, and the owner's alarms arrive.

## Item 1: no dependency prompt without a merge dependency
A blocked agent with no gate has an empty `cannot_land_until` both when its merge dependencies landed and when it never had
any. `wake_reasons` now also asks `fleet.json` for a merge dependency. The key stays `deps:<prs>`, so a reason already
posted is not posted again.

## Item 2: the end of a wake fits its reason
`fleet_delivery.ending` is the one rule, used by the resume text and the bus post: a `stalled:` or `gate:` reason ends
"Then continue your brief and /sdlc:save."; any other ends "Save only if your status changed." The wake `bus.py` sends
is always for a message, so it carries the second ending. The base-moved broadcast is information and orders nothing;
`order_rebase` still orders the one agent whose open PR lacks the base. The orchestrator's wake is one command.

## Item 3: looking changes nothing
`orchestrate` marks the orchestrator's mail read only for a real step (`--run`, not the watcher's `read=False`) whose
`SDLC_AGENT_NAME` is `orchestrator`, which the launcher sets; every other caller lists it with `bus.pending`. `base.sha`
is written only on a real step, so a dry run still reports the move and the next real step still broadcasts it.

## Item 4: the owner's notices arrive, once
They were sent by the orchestrator to itself, and the bus drops a reader's own messages. `tell_owner` now sends as
`fleet-watch`. `log_for_owner` (log and desktop only) is for a notice about the orchestrator's own session, so it does not
wake the session that waits: stall, unreachable, duplicate, fork, and its own gate refusal. A gate refusal reaches the bus
once (from the refused agent), and the trust gate's text names the only remedy, which is the owner's.

```mermaid
flowchart LR
  N[notice] --> O{about the orchestrator?}
  O -->|yes| L[stalls.log and desktop]
  O -->|no| T[stalls.log and desktop] --> B[orchestrator inbox]
```

Review: a forked resume records no reason key, so it can repeat after each cooldown; `tell_forked` now tells once per
session id (`forked.json`). The silent-session notice now reaches the orchestrator, so it says the restart is the owner's
call.

**Rule: text that comes from outside reports never wakes the orchestrator and is never put on its bus.** A standing agent's
notice (its digest path, its source's errors) is built from reports written outside the fleet, and the orchestrator has a
shell and fleet powers. `fleet_standing` therefore uses `log_for_owner`: the log and the desktop, for the owner only.

## Item 5: a step nobody watches respects the cleanup gate
`orchestrate` runs `prune` for real only on a real step with `gates.cleanup` at `auto`, as `reap` already does; otherwise
`prune` gets `run=False` and the step reports `would_prune`. `fleet.py prune --done --run`, typed by a person, is unchanged.

## A signal that lands while a step is starting
On `main`, a SIGTERM or SIGHUP arriving before `subprocess.Popen` returned exited `bounded()` with no process to end, so the
step outlived the check. While there is no process the handler only notes the signal; after the assignment a noted signal
exits as before, so `finally` ends the group. If `Popen` itself fails, `finally` still exits on it. No signal mask: the step
would inherit it.

```mermaid
sequenceDiagram
  participant S as signal
  participant B as bounded()
  participant P as step group
  B->>P: Popen
  S-->>B: while Popen returns: noted
  B->>B: assigned, noted? exit 128+n
  B->>P: finally: kill group
```

## Pitfalls
| Hazard | Where | State |
|---|---|---|
| dependency prompt to an agent with no dependency | `scripts/fleet_waves.py` `wake_reasons` | fixed, verified |
| a wake with nothing to do asks for a save | `scripts/fleet_delivery.py` `ending` | fixed, verified |
| looking marks mail read or records the base | `scripts/fleet_waves.py` `orchestrate`, `base_moved` | fixed, verified |
| owner notices dropped as own messages | `scripts/fleet_watch.py` `tell_owner` | fixed, verified |
| sessions removed against the gate | `scripts/fleet_waves.py` `orchestrate` | fixed, verified |
| `order_rebase` and `fleet.py wake --all` still ask for a save | `scripts/fleet_waves.py`, `fleet_manual.py` | deferred: a rebase does change the status; `fleet_manual.py` is not this branch's |
| `one_each` stops an idle duplicate session whatever the gate | `scripts/fleet_single.py` | deferred: outside these items |
| a repeating fork notice would wake the orchestrator each time | `scripts/fleet_delivery.py` `tell_forked` | fixed, verified |
| standing-agent notices now wake the orchestrator with the path of a digest built from untrusted reports | `scripts/fleet_standing.py` | fixed, verified |
| docs and the end-to-end fixture still describe the old broadcast and prune behaviour | `scripts/e2e_fleet.py` | deferred: outside this branch's files (`fleet.md` is corrected) |
| an in-progress agent resumed only for unread mail is not told to continue its brief | `scripts/fleet_waves.py` `wake_waiting` | deferred: the ending follows the reason keys, and the session hooks still nudge |
| measured effect (prompts, notices delivered) | running fleets | not checked: needs watchers on the new code |
| a signal during `Popen` left the step running | `scripts/perf.py` `bounded` | fixed, verified |
| a second signal during `kill_group` could cut the kill short | `scripts/perf.py` `bounded` | deferred: predates this change |
