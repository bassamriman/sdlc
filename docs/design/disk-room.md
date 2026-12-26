# What takes the room

The owner sees what a fleet holds on the disk, including what its sessions keep in Claude Code's folder, and a fleet that
stops for lack of space says where the space went. Nothing new is deleted.

Repairs: 22, 25

## du

Per agent (and the orchestrator, and standing agents): the workspace, the job folders and the session records, in
allocated bytes, largest first, with the shared parts as one line of their own. Sessions that are not this fleet's are one
sum with no name, outside the fleet's total: another fleet's names do not belong in this fleet's report.

A job folder is an agent's when its own state record carries the fleet's session name and works under the fleet root, or
when its id is in the session listing or the saved sessions file. A record is an agent's when its id is one of those, or
it sits in the records folder of the agent's own workspace (which finds sessions whose job record is already gone).

The walk has one time limit: 60 seconds for `du`, which a person asks for and which says so on stderr before any walk, and 3 seconds inside
a refusal and a warning. What is quick is read first, records then workspaces and shared, in at most half of the time; the
job folders follow in turns, each an equal share of what is left, the unfinished going round again, so a big one cannot
starve the rest. A sum cut short says "at least", one of which nothing was read says "not measured", and a row with such a
part is listed first, since it may be the largest. In the text, rows under 1% of the total are one line; `--json` keeps
all. A folder that vanishes while it is read is left out.

```mermaid
flowchart LR
  R[records] --> W[workspaces and shared] --> J[job folders, in turns] --> O{time up?}
  O -- no, unfinished ones --> J
  O -- yes --> P[say at least, or not measured]
```

## Refusal and warning

Both name the three largest users, one per line, each with what can be done. The first line of a refusal is unchanged: the
status page reads it. The fleet's cap (`limits.disk_gb`) counts what it counted before, the shared parts and the
workspaces, and its refusal names only those: deleting from a job folder would not help it.

## Telling an agent about its job folder

The telemetry disk row cannot drive this: telemetry is off by default. The watcher already asks `fleet_disk.warning` on
every tick, so the look happens there, at most every 15 minutes, under 3 seconds for the whole pass, and only at the job
folder of the present session of each agent that is not done, retired or paused. Over 2 GB the agent gets one quiet
message (it wakes nobody) and is told again only after a complete walk showed it below. A walk cut short that already
counted 2 GB is enough to tell. The leading agent gets half the pass, then all take turns; while one is unfinished the next
pass is led by the next agent, so that a large folder gets a long read in its turn. The agent decides what
to delete.

## A finished agent's folder

An unread message used to keep a done agent's folder for ever. It still does when it is addressed to the agent by name, or
was sent to everyone before the agent saved done. One sent to everyone after that only announces something and keeps
nothing. "Saved done" is the time the saved context was last written; with no such time, or one later than now, the folder
is kept. The kept line appears in the step's output once per message, and the same line goes to the orchestrator as one
message, because a step the watcher runs has no reader. A folder is also kept for five minutes after a wake of its
agent, read or not, since a resumed session reads its messages before it is listed. The price: when that wake was the epic's
last step, the watcher ends and the folder waits for the next `orchestrate` or `cleanup`. A retired agent is never
woken, so its line says the folder stays; no command is offered, because deleting a clone by hand skips the archive and
the record that keeps the agent done. A dry run always shows it. `prune --done` and `retire` are
unchanged: they remove no session they kept before.

A retired agent whose folder has no saved context fits no cleanup rule. It is listed with its size and why, and left.

The order at the end of an agent's life is under test: merged, `/sdlc:pr done`, retire, folder released by a later step,
never by the retiring session and never while it is listed busy; releasing a folder deletes no branch.

```mermaid
flowchart TD
  D[agent saved done] --> U{unread message?}
  U -- "by name, or to all before done, or time in doubt" --> K[keep; say it once per message]
  U -- "none, or only to all after done" --> M{PR merged and nothing unpushed?}
  M -- no --> K2[keep and say why]
  M -- yes --> R[release the worktree; the branch stays]
```

## `du` as text

`fleet.py du` prints the lines above; `du --json` prints the same data as fields.

## `migrate` is gone

The one-time conversion of full clones to worktrees is removed with its module and tests. `carry`, which keeps a released
worktree's ignored files, moved to the cleanup module that uses it. A fleet that still has full clones works as before: no
step releases them and `retire --delete-clone` stays the way to remove one. The guard still knows the word.

A standing agent tells its owner a disk refusal once: refusals are compared by their kind, since the free space and the
sizes in them move on every poll.
