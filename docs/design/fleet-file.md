# fleet.json, status words, folder trust

## fleet.json is checked at every load
`init`, `sync`, `resume` and every other command read the file through one check (`fleet_core.load_fleet`). A mistake
is one line naming the agent, the key and the value, and all of them are listed at once. The refusal is a `BadFleet`:
a command ends with those lines, and the watcher, which outlives bad input, logs them and tries again.

- Refused: a dependency on no agent; a circle of dependencies; two agents with one name, or one branch of one
  repository (however it is spelled); an unknown phase, permission mode, `merge_by` or `workspace`; a gate or gate
  value that does not exist; a wrong type.
- A circle is one that can never move. Each agent has two steps, opening its PR and landing it: a start dependency
  holds the first, a merge dependency the second. So `a` starting on `b` while `b` lands after `a` is allowed.
- Numbers follow what the code already accepts: `check_slots` is a positive whole number; `limits.free_gb`,
  `limits.disk_gb` and the `*_seconds` settings are zero or more.
- An unknown key is a warning, said once per process.
- `init` also needs `name`, and `repo` or `path` and `branch` for each agent. A file already in use is not refused for
  those.
- `init` checks before it writes anything: the old file stays, nothing is cloned.
- A file that turns bad under a running fleet: hooks keep the strictest gates, and no step of the fleet acts.
