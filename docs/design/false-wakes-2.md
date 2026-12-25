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

The limits are per call, so a hung remote would cost them once for every agent. After `gh pr view` or the fetch of
`landed` times out, it is not asked again until the next tick.

An unknown base tip is taken from the other side of the comparison, also when it was the first read that got no answer.

Not limited: local `git` calls in a tick (status, merge-base, rev-parse). A stuck filesystem can still stop the watch.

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
    W->>G: ancestor of origin/HEAD? status clean? (30 s each)
    W->>C: import fleet (60 s), only after those
    alt any answer is no, or none comes
      W->>W: keep running, one watch.log line per commit, ask again after the next tick
    else
      W->>W: watch.json (last, owed), watch.log, execv, same pid
    end
  end
```

### What may be restarted into
The watcher runs outside every session's hooks, so it restarts only into a checkout that is clean (untracked files
included) and whose commit is on, or behind, the remote's default branch (`refs/remotes/origin/HEAD`). A missing ref means
no self-reload, and `watch.log` says so. The tracked upstream is not enough: it is any branch someone pushed. (Added to
the brief by the orchestrator after review.) Still open: whoever can write the plugin's `.git` can fake the tracking ref, and files git
ignores are not looked at; the hooks already load from that folder.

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
| unmerged or edited plugin code is run by the watcher | `fleet_watch.checkout_refusal` | fixed, verified |
| a first read with no base tip woke the orchestrator | `fleet_watch.same_base` | fixed, verified |
| the limits added up per agent in one tick | `fleet_state.hung` | fixed for `gh pr view` and the fetch, verified |
| local git calls in a tick have no limit | several modules | deferred: outside the five calls the brief lists |
| `claude stop` that timed out is "not stopped" even if it worked | `fleet_sessions.stop_and_wait` | deferred: the brief's answer, and the next tick asks again |
| a fork whose cleanup timed out is reported as removed | `fleet_delivery.tell_forked` | deferred |
| a commit that lands while the watcher starts is taken as the running one | `fleet_watch.watch` | deferred |
