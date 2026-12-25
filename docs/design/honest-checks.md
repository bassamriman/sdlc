# Honest checks

A check always ends, and green says what ran. Only `scripts/check.py`, `perf.py` and `state.py` change.

## A step has a limit

```mermaid
sequenceDiagram
  participant C as check.py
  participant P as perf.bounded
  participant S as step (own process group)
  C->>P: command, limit from timeout_s (1800s unset)
  P->>S: start
  alt ends in time
    S-->>P: exit code, output
  else over the limit
    P->>S: kill the group
    P-->>C: partial output, "timed out after Ns (timeout_s)"
    Note over C: fail, never missing or ratchet
  end
  P->>S: kill the group (leftover children)
```

`timeout_s` is one number or `{step: seconds}`; anything else is a malformed definition (exit 2). It is not part of
the fingerprint: it does not say what green means.

## A killed check leaves no orphan

The slot's lock file holds `{agent, pid, since, pgid, pgid_started}`, emptied and rewritten by each holder.

```mermaid
flowchart TD
  T[slot taken, lock held] --> R{file names a dead check.py and a live group?}
  R -- no --> W[write my own line]
  R -- yes --> L{leader's start time = recorded?}
  L -- yes --> K[SIGKILL the group] --> W
  L -- no or unknown --> P[print one line, end nothing] --> W
```

## Who queues

```mermaid
flowchart TD
  S[check starts] --> Q{a command for any step other than lint or format, or for perf?}
  Q -- no --> R[run at once, no slot]
  Q -- yes --> F{free slot?}
  F -- yes --> R2[hold it and run]
  F -- no --> W["WAIT: slot 0 is held by api since 14:03 (pid 4242), repeated each minute"] --> F
```

There is no order among waiters.

## Green says what ran

```mermaid
flowchart TD
  V[verdicts] --> T{a step named test* is pass or ratchet?}
  T -- yes --> G["GREEN (lint pass, test pass): tree recorded, ..."]
  T -- no --> N["GREEN, NO TEST RAN (lint pass): ... Do not report this as tested."]
```

Each run logs one `check` row, red ones included: `steps` (with `perf` when its command ran), `green`, `tested`,
`seconds` per step, `waited` for the slot, `mode`, `head`. `green` on the row now includes the perf result.

## The whole output is kept

A step that is not `pass` (perf too) writes all it printed to `.sdlc/check/<step>.log` (`/` in a name becomes `-`)
and prints the path under its last 12 lines. `.sdlc` is outside the recorded tree.

## The commit's need, said early

With `gates.record` on, a changed source file (`guard.SOURCE_EXT`) and no change under `docs/design/` prints one
warning before the first step and again after the last line. The verdict and exit code do not change.

## `land`

An optional list of step names, each with a command, for `fleet.py land` to run on the merged result; `check` ignores
it. It joins the fingerprint only when present, so no clone has to check again. A tracked definition with no `test*`
step in `check` or `land` is warned about by name.

## Pitfalls

| Hazard | Where | State |
|---|---|---|
| A step's child that calls `setsid` itself (a nested check's step is one) leaves the group and survives the limit | `perf.bounded` | deferred, verified |
| `bounded` installs a signal handler, so it works only in the main thread; every caller is there | `perf.bounded` | accepted, inferred |
| SIGHUP killed check.py and left the step, in its own session, running unbounded | `perf.bounded` | fixed: handled like SIGTERM, verified |
| A reused pid or group id could name a stranger's process | `check.end_orphan` | fixed: the leader's start time must match, verified |
| A group whose leader is gone while members live cannot be confirmed, so it stays | `check.end_orphan` | deferred by design, inferred |
| A check killed in the moment between starting a step and recording its group leaves an unrecorded orphan | `check.note_step` | deferred, the window is one `ps` call, verified |
| An orphan is only found by the next check that takes the same slot; a fleet with no slot limit has no file | `check.check_slot` | accepted, verified |
| A step named `lint` that in fact runs a heavy suite runs beside other checks | `check.queues` | accepted: the name is the rule, inferred |
| A check killed from outside (SIGKILL, or SIGTERM between steps) leaves no row | `check.run_checks` | accepted by the brief, inferred |
| A log from an earlier red run stays after the step passes | `perf.keep_output` | accepted: only a path just printed is current, inferred |
| An installed plugin older than this ignores `land`, so its green record differs from the new one once `land` is added | `state.fingerprint` | deferred: reload sessions first, verified |
