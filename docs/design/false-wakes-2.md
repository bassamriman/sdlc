# false-wakes-2: design record

Round 7, second half: the fleet's watcher cannot be hung by a command in its own modules, and it loads new code by itself.

## Item 6: a time limit on each command the watcher runs
A command that never answered stopped the watch without a word. A timeout now reads as the unknown answer the caller
already had a branch for.

| Call | Limit | On timeout |
|---|---|---|
| `git ls-remote` (`base_sha`) | 30 s | no base tip; the other clones are not asked, they share the origin |
| `gh pr view` (`pr_merged`) | 30 s | no answer |
| `git fetch` (`landed`) | 60 s | not landed; stale refs are not asked |
| `claude stop` (`stop_and_wait`, fork cleanup) | 30 s | not stopped |
| `claude --resume` (`resume_with`) | 120 s | wake failed |
| `claude --bg` launch (`launch_new`) | 120 s | not reported as launched; recorded as maybe started |
| `claude stop` and `rm` (`prune`) | 30 s | not removed; the session stays listed for the next step |

A resume or a launch that timed out may still have started its session. A timed-out resume is marked in the wake ledger, so
the restart cooldown covers even a wake with no reason key, and the next try reads the session listing first. A timed-out
launch gets the launch grace.

One thing the limit uncovered: `watch_tick` compared an unreadable base tip ("None") with the last one and read it as a
move, which would wake the orchestrator for a slow network. It now keeps the last known tip.

The limit ends the direct child; a program that child left behind is not killed, because a resume's child may be the
session that did start.

## Item 7: the watcher loads new code by itself
A running watcher never loads new code otherwise. After each tick `watch` asks git for the plugin's commit, after a failed one too: a watcher whose tick always fails is the
one that most needs new code. `last` and `owed` are then the ones from before that tick. Never in the middle of a tick.
(A change to the brief, which said a completed tick; approved by the orchestrator.)

```mermaid
sequenceDiagram
  participant W as watch
  participant G as git
  participant C as child python
  W->>W: tick, then status file
  W->>G: rev-parse HEAD (30 s)
  alt same commit, or no answer
    W->>W: keep running
  else new commit
    W->>C: import fleet (60 s)
    alt import fails: checkout half updated
      W->>W: keep running, ask again after the next tick
    else
      W->>W: watch.json (last, owed), watch.log, execv, same pid
    end
  end
```

A new process takes `last` and `owed` from `orchestrator/watch.json` when it is under ten minutes old. If git did not answer
at the start, the first commit it does answer is the one compared with.

## Item 8: the status file
After every tick, failed ones too, `watch` calls `fleet_status.write(root)`, imported inside the call. No module: nothing
happens. A failure, a raise or the `False` the real module returns, is logged to `watch.log`.

## Pitfalls
| Hazard | Where | State |
|---|---|---|
| a slow origin reads as a base move | `fleet_watch.watch_tick` | fixed, verified |
| a timed-out resume with no reason key skips the cooldown | `fleet_sessions.attempt_wake` | fixed, verified |
| a watcher whose tick always fails never loads the fix | `fleet_watch.watch` | fixed, verified |
| the import check does not reach modules imported inside functions | `fleet_watch.importable` | deferred, inferred |
| `claude stop` and `rm` in a prune had no limit | `fleet_clean.remove_session` | fixed, verified |
| a watcher started before this merge needs one restart by hand | running watchers | open: a step after the merge |
