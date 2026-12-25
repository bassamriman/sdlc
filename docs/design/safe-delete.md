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

## Removing a workspace

`remove_workspace` never falls back to `rmtree` for a linked worktree: a store that cannot be found or a refusal by
`git worktree remove --force` raises `NotRemoved` with the reason. The reaper lists the agent under `kept`; `retire
--delete-clone` prints it under `not_retired`, exits 1 and does not mark the agent retired. The reaped record is written
only after the folder is gone.

```mermaid
sequenceDiagram
    participant R as reaper
    participant S as store (git)
    R->>R: copy .sdlc and ignored files to the archive
    R->>S: git worktree remove --force
    alt removed
        R->>R: write orchestrator/reaped.json, log freed
    else store missing or git refuses
        R->>R: kept with the reason (no record, no freed row)
    end
```

## A session listing that fails

`listed_sessions()` reads a failed listing as "no sessions". The reaper and `migrate` now ask `listing_or_none()`: on None
the reaper keeps every done worktree and the shared installs and says `sessions could not be listed`, and `migrate`
converts nothing. `retire --delete-clone --run` exits 2 and changes nothing, also with `--force`; when the process does
not stop it keeps the folder, exits 1 and does not mark the agent retired. A plain `retire` is unchanged.
`prune_victims` drops a copy only when the agent's real session is in the listing it acts on, and never a running copy for
a real one that is not running: a lookup that failed and fell back to an old cached id cannot make the real session look
like a duplicate. A failed listing is empty and prunes nothing.

## Reset saves first

`reset` stops the session, backs the work up, and only then runs `claude rm` and clears `.sdlc`. `save_branch` builds the
backup commit with a throwaway index and checks the new branch, and that the agent branch has nothing the backup lacks; any
failure says `nothing was reset` with git's error and leaves files, HEAD, index, branches and session as they were.
Stashes are not backed up: the clone stays, and so do they.

```mermaid
sequenceDiagram
    participant R as reset
    participant C as claude
    participant G as git
    R->>C: stop
    R->>G: add + write-tree (throwaway index), commit-tree
    alt git fails, or the agent branch holds more
        R->>R: exit "nothing was reset"
    else confirmed
        R->>G: update-ref backup, point HEAD at it
        R->>C: rm
        R->>G: switch -f -C agent-branch origin/base
        R->>R: remove .sdlc
    end
```
