# What takes the room

The owner sees what a fleet holds on the disk, including what its sessions keep in Claude Code's folder, and a fleet that
stops for lack of space says where the space went. Nothing new is deleted.

## du

Per agent (and the orchestrator, and standing agents): the workspace, the job folders and the session records, in
allocated bytes, largest first, with the shared parts as one line of their own. Sessions that are not this fleet's are one
sum with no name, outside the fleet's total: another fleet's names do not belong in this fleet's report.

A job folder is an agent's when its own state record carries the fleet's session name and works under the fleet root, or
when its id is in the session listing or the saved sessions file. A record is an agent's when its id is one of those, or
it sits in the records folder of the agent's own workspace (which finds sessions whose job record is already gone).

The walk has one time limit. The fleet's own sessions are read first and everyone else's last; every sum that holds a part
cut short says "at least". A folder that vanishes while it is read is left out.

## Refusal and warning

Both name the three largest users, one per line, each with what can be done. The first line of a refusal is unchanged: the
status page reads it. The fleet's cap (`limits.disk_gb`) counts what it counted before, the shared parts and the
workspaces, and its refusal names only those: deleting from a job folder would not help it.

## Telling an agent about its job folder

The telemetry disk row cannot drive this: telemetry is off by default. The watcher already asks `fleet_disk.warning` on
every tick, so the look happens there, at most every 15 minutes, under 3 seconds for the whole pass, and only at the job
folder of the present session of each agent that is not done, retired or paused. Over 2 GB the agent gets one quiet
message (it wakes nobody) and is told again only after a complete walk showed it below. A walk cut short that already
counted 2 GB is enough to tell; the next pass starts with the first agent this one did not finish. The agent decides what
to delete.
