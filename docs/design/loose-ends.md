# Loose ends: an epic that ends, no wake for nothing, input that is checked

Repairs: 21, 22, 33, 41

## One way out of a folder
`retire --delete-clone` and the cleanup give up a folder through the same function. The saved state and the ignored files go
to `.sdlc/archive/<agent>/`, then the folder goes. Only an agent that is done is recorded, because the record makes it count
as done: a forced retire of an unfinished agent archives its state and leaves it not done.

```mermaid
flowchart LR
  A[stop the session] --> B[archive] --> C[remove the folder] --> D{done?}
  D -- yes --> E[record: counts as done]
  D -- no --> F[mark retired only]
  E --> G[end its shells]
  F --> G
```

A session that retires itself is stopped last, after everything is recorded.

## A command that fails stops the verb
- `retire --force` and `retire --delete-clone` mark nothing when the session did not stop. A plain `retire` of a done agent
  behaves as before.
- `reset` fetches before it stops anything, and stops when the fetch fails. When `claude rm` leaves the session listed, or
  the switch fails, the agent is paused and the message names the branch that holds its work.

## Background shells
Claude Code gives each shell a process group of its own, led by a direct child of the session's process. While the session
lives, `retire` records those groups and each process in them with its start time. After the session stopped, a group is
signalled only while one recorded process, with that start time, is still in it. The caller's own group is never one of them.

Not done, and said in the output instead: a session with no process, or no process list, gives nothing to prove by, so
nothing is ended. A process that left its group for one of its own is not followed.
