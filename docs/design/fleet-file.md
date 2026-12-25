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

## The saved status line
`fleet_saved.status_of` is the one reading, used by the fleet, the status page and the report to the orchestrator.
The first word is the status (`blocked: why`, `blocked - why`, `blocked (why)`, `Blocked`), the rest its reason.
`blocked:<gate>` names a gate, as before. A word not on the list reads `unknown`: the agent counts as at work, and
never as `pr-open` or `done` from that line.

## Gate values
Only gate names and values on the list are ever joined into the gate text. An invalid value reads as the strictest one
for its gate. Only the JSON value `true` is autopilot; a value that is not `true`, `false` or absent reads as every
gate strict.

## Folder trust
```mermaid
sequenceDiagram
    participant O as owner
    participant P as plugin
    participant C as Claude Code's file
    O->>P: trust --run (own shell)
    P->>P: refuse the fleet a session could have made
    P->>P: resolve each folder; skip what leads outside the root
    P->>C: read, change, replace; look again (up to 5 times)
    P->>P: save the owner's yes
    Note over P: later, for each folder the plugin makes
    P->>C: the same checks, then mark it
```
- Marked: folders inside the fleet's root, by the path as resolved at the moment of marking. `trust --run` names each
  skipped folder with the reason and exits 1.
- The owner's yes counts only with its proof in Claude Code's file, where `trust --run` marked the orchestrator's folder
  and no session may write.
- Nothing is marked when the owner's yes or `.sdlc` is a link, when the root lies in an agent, orchestrator or resources
  folder of another fleet (read from disk), or in the session's own workspace. A parent `fleet.json` that cannot list
  its folders refuses trust.
- A store or working copy is marked where it is made (`fleet_store`), so `reset` and `land` are covered.
- git has 10 seconds to say which repository a folder is; no answer means not trusted.
- Claude Code cannot be locked out of its file. A change made while ours is prepared, written in place as we swap, or
  written over ours is kept, or, when it cannot be put back without undoing a later one, reported. An empty or half
  written file is waited for, never filled. A change that renames a new file into place in the instant between our last
  look and our swap is not seen.

## Pitfalls
| hazard | where | state |
|---|---|---|
| a refusal ending the watcher | `fleet_file.BadFleet` | fixed, tested |
| a folder swapped between test and write | `trust.own_key` | fixed: the resolved key that was tested is written |
| the last-instant rename described above | `trust.swap` | deferred: no portable way to see it |
