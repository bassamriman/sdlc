# Deletions that do not know keep

Rule: a deletion may become less likely, never more likely. Unknown means keep, and say why.

## Git that does not answer

`fleet_store.git_try` returns whether git succeeded, its output and the first line of its error (60 s limit; a timeout or
OSError is a failure). `unpushed` asks `status`, `for-each-ref` and `log` through it; a failure adds
`git could not answer in <repo>: <error>` first in the list, so every caller that keeps work on a non-empty list keeps it,
and no further question is asked. An answer for another folder is no answer: when `rev-parse --show-toplevel` is not the folder
itself (a lost `.git` inside another repository), the folder is kept. `cherry` goes through it too: a failed one must not read as "landed".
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
failure says `nothing was reset` with git's error and leaves files, HEAD, index, existing branches and session as they were.
A held `index.lock` is refused before anything is written, and the agent branch is checked even with nothing to back up.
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

## Archiving again

A kept workspace is archived again on the next pass. `clear_links` first unlinks every link in the archive that the copy
would write to (the path itself, a parent, or an entry below it), so nothing outside the archive is written through an
earlier pass's link. A pass that cannot archive keeps the workspace and says why.

## Every deletion, what it asks, and what a missing answer does

| Deletes | Where | Asks first | No answer |
|---|---|---|---|
| done agent's worktree folder | `fleet_reap.remove` | session listing, saved `done`, not busy or waiting, no unread, PR merged, `unpushed`, `cleanup` gate | listing, merge or git: kept and said |
| shared installs and caches | `fleet_reap.drop_shared` | every agent done (all), or no lockfile asks for it (unused), `cleanup` gate | listing: kept |
| clone folder, and the agent folder if only the brief is left | `retire --delete-clone` | listing, saved `done`, unread, busy (unless `--force`), `unpushed`, the process stopped | listing: exit 2; git or stop: kept |
| ignored rebuildable folders of a retired clone | `retire`, `prune` | `git ls-files`: nothing tracked or unignored inside | git: kept. Sessions are not asked |
| session, `.sdlc`, the agent branch's position | `reset` | listing, one live copy, the process stopped, a confirmed backup | each: nothing is reset |
| old clone after conversion | `migrate` | listing, stopped, no hooks, submodules, stash or `unpushed` | listing or git: not converted |
| half-made worktree of a failed conversion | `migrate` | made by this run; the old clone is put back | not applicable |
| stray copies and finished sessions | `prune` (`claude rm`) | listing, the real session listed, idle; finished also saved `done` and no unread | listing: nothing pruned |
| job record of a retitled session | `rename` (`claude rm`) | listing, not busy, the process stopped | listing: nothing removed |
| a fork made by a resume | `fleet_sessions.resume_with` | its id from the resume's own output | no id: nothing removed |
| leftovers of a failed `worktree add` | `fleet_store.clone` | the folder did not exist before | not applicable |
| the new store's default branch | `fleet_store.ensure_store` | store just cloned | not applicable |
| replaced or unused dependency installs | `fleet_deps` | a complete new copy; `deps` skips busy agents | **listing: nobody reads as busy (not covered)** |
| merged local and remote branch | `/sdlc:pr done` | PR state `MERGED`, `branch_delete` gate | not merged or unknown: stop |
| nothing | `sweep` | lists only; `unpushed` | git: not listed |

Known and deferred to a later round:
- `deps --run` takes the busy agents from `listed_sessions()` (`fleet.py`), so a failed listing reads nobody as busy.
- `retire --delete-clone` run by the agent on itself removes the folder before its own session has stopped.

Also seen, not changed:
- `retire --delete-clone --force` asks `unpushed` before it stops a busy session, not again after.
- `reset` does not read the exit codes of `fetch` and `switch` before it clears `.sdlc`; the work is on the backup by then.
