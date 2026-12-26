# Loose ends: an epic that ends, no wake for nothing, input that is checked

Repairs: 15, 21, 22, 24, 33, 41, 46, 49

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

## Unread messages of a finished agent
The cleanup still keeps such a folder. `retire <agent> --force --delete-clone --run` releases it: the unread messages go to
`.sdlc/archive/<agent>/unread.md` and are printed. With `--delete-clone`, `--force` skips only the unread and the saved-status
checks. A session at work or waiting on a person, sessions that cannot be listed, a process that did not stop, unpushed work,
an archive that cannot be written and a removal git refuses all still keep the folder.

A group of shells is also left when it holds a claude process, or a process that does not descend from the session.

## No wake for nothing
```mermaid
sequenceDiagram
  participant S as step
  participant O as origin
  participant L as step lock
  S->>O: base tip, fetch for open PRs (time limit, no lock)
  O-->>S: an answer, or none: nothing is reported behind
  S->>L: take
  L-->>S: held: read the gates, order rebases, wake
```
- A quiet message is not counted by the watcher: not in its signature and not as a reason to wake the orchestrator.
- A wake the fleet sends itself takes the step lock and then reads the wake gate.
- A rebase order and a broadcast ask for a save only if the status changed.
- A place in the check queue untouched for 30 seconds is a waiter that hangs, and counts as no work.

## Input and display
- `init` refuses an agent named like a folder of the fleet: `orchestrator`, `resources` or a standing agent, in any case
  of letters. A fleet already in use is not refused for it.
- `deps.shared` must be `true` or `false`, at every load.
- `deps --run` takes its own look at who is at work and stops, changing nothing, when the sessions cannot be listed.
- A merge whose branch names no agent is named by the agent that saved its PR.

```mermaid
flowchart LR
  R[merge row] --> A{agent in the row?}
  A -- yes --> N[that name]
  A -- no --> P{a saved PR matches?}
  P -- yes --> N
  P -- no --> X[no agent]
```

The perf timeout test bounded the whole check by ten seconds, so a busy machine could fail it. It now asserts that the
command after the sleep never ran.
