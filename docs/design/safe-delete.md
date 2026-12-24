# Deletions that do not know keep

Rule: a deletion may become less likely, never more likely. Unknown means keep, and say why.

## Git that does not answer

`fleet_store.git_try` returns whether git succeeded, its output and the first line of its error (60 s limit; a timeout or
OSError is a failure). `unpushed` asks `status`, `for-each-ref` and `log` through it; a failure adds
`git could not answer in <repo>: <error>` first in the list, so every caller that keeps work on a non-empty list keeps it.
`landed_on` keeps `git_out`: its `rev-parse --verify -q`, `merge-base` and `diff --quiet` exit non-zero in normal use.

## Stashes

In a full clone each `git stash list` line is work (asked through `git_try`, so no answer keeps the folder too). A linked
worktree's stash list is shared by the whole store and survives the folder, so it is not counted there.
