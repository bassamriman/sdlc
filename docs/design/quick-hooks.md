# quick-hooks: cheaper hooks, a timing log that stays small

Rule above all: no decision changes. Unknown, a timeout or a crash stays a refusal.

## Slice 1: the timing log

One row per hook process (dispatcher, compaction, reviewer and stop hooks), no command text:

`{ts, sha, kind: "hook", event, tool, sid, ms, cpu, checks: {name: [ms, cpu]}}`

- `ms` is wall time inside the process; `cpu` is the CPU of the process and of the programs it waited for.
- One file per month, `hooks-YYYY-MM.jsonl`. A guard or isolate run on its own has an empty `event`.
- Nothing is deleted. A finished month, and the old `hooks.jsonl`, are compressed into `hooks-YYYY-MM.<stamp>.jsonl.gz` by a
  detached process under a lock. The plain file is removed only after the copies were read back with the same bytes and rows, and
  it is unchanged and still unwritten for a day. `<stamp>` comes from the file's first line: while the plain file exists, readers
  leave its copies out, so a row is never counted twice, also after a crash at any point.
- The packer is never started by a PreToolUse hook (a gate's time limit is not spent on housekeeping) or below 1 GB of free disk.
- Writing a row prints nothing and never changes a decision or an exit code.
- reflect reads line by line and opens only the months in its window. It compares a hook's latest commit with the one before by
  median CPU time (20%, at least 5 ms and 5 calls on each side) and names both commits (the baseline is the nearest earlier commit with 5 calls); wall p95 stays for the 50 ms budget, and
  the longest wall time makes a single slow call visible. A hook killed at its time limit writes no row.
- A copy without a git commit writes the plugin's version instead, so it can still be told apart.
- The packer is started at most once an hour.

SessionStart and the hooks that only run record.py write no row.

## Slice 2: start-up

- Loaded at the place of use: the notifier in isolate, the guard set in prlink, the bus and fleet modules in the stop hook,
  subprocess in targets. An import that fails where a refusal needs it still refuses (isolate) or fails the hook loudly (stop:
  exit 1 with the traceback, no decision).
- targets looks up no alias for words built into git for many years (git ignores such an alias); a test compares the list with
  `git --list-cmds=builtins`. A lookup has a time limit and raises when it passes, which refuses.

```mermaid
sequenceDiagram
  participant H as hook process
  participant M as hooks-YYYY-MM.jsonl
  participant P as packer (detached)
  participant R as reflect
  H->>H: run checks, write the answer
  H->>M: one row (errors swallowed)
  H-)P: start, not from PreToolUse, when a file is due
  P->>P: lock, compress by month, read back
  P->>M: remove only if the copies match and the file is unchanged
  R->>M: line by line, months in the window
  R->>R: skip the copies of a plain file that is still there
```

| Pitfall | Where | State |
|---|---|---|
| a row appended while packing is lost | hooktime.pack_one | fixed, tested |
| a crash leaves no complete copy, or two that are both counted | hooktime.pack_one, hooktime.lines | fixed, tested |
| compressing a large log runs into a gate's time limit | hooktime.write_row | fixed, tested |
| a write after the last check of the file and before its removal | hooktime.pack_one | deferred: needs a writer after a day of silence, within microseconds |

Repairs: none
