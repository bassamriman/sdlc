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

A resume or a launch that timed out may still have started its session. A timed-out resume is marked in the wake ledger, so
the restart cooldown covers even a wake with no reason key, and the next try reads the session listing first. A timed-out
launch gets the launch grace.

One thing the limit uncovered: `watch_tick` compared an unreadable base tip ("None") with the last one and read it as a
move, which would wake the orchestrator for a slow network. It now keeps the last known tip.

The limit ends the direct child; a program that child left behind is not killed, because a resume's child may be the
session that did start.
