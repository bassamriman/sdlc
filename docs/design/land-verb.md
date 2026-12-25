# fleet.py land

`fleet.py land <PR url>` proves a pull request before it is merged: it builds the tree the base would have after the merge, runs
the base's own check on it, and writes a verdict in `<root>/orchestrator/land/`, where no agent may write. It merges nothing.

Files added: `scripts/fleet_land.py` (the run and the verdict), `scripts/land_tree.py` (the git side, split out to stay under 300
lines; not in the brief's list, agreed with the orchestrator).

## Flow

```mermaid
sequenceDiagram
  participant O as orchestrator
  participant L as fleet_land
  participant G as gh
  participant S as shared store
  participant W as land worktree
  O->>L: fleet.py land <url>
  L->>G: pr view (number, head, base, draft, state, merge commit)
  alt no answer or a missing field
    L-->>O: exit 2, older green revoked
  end
  L->>S: fetch base and pull/n/head into refs/land/
  alt fetched head is not headRefOid
    L-->>O: exit 2
  end
  L->>S: merge-tree
  alt conflict
    L-->>O: verdict not green, files, exit 1
  end
  L->>S: show base:sdlc.check.json
  alt base has none
    L-->>O: exit 3
  end
  L->>W: commit-tree, reset, clean (dependencies stay)
  L->>W: steps in a check slot, SDLC_* removed, scratch SDLC_DATA_DIR
  Note over W: the PR's code runs here, with the orchestrator's OS permissions
  alt a step cannot start
    L-->>O: exit 2, no verdict
  end
  L->>S: diff merge-base..head (name-status)
  L->>L: holds: draft, sdlc.check.json changed, test file deleted or renamed
  L->>L: verdict file (temp + rename) and one usage row
  L-->>O: exit 0 or 1, 3 when held (green or red)
  Note over L,O: green with no hold: last line is gh pr merge <url> --merge --match-head-commit <head>
  O->>G: that command, alone (allow.py takes the flag with a 40 hex value only)
```

## Settle after the merge
```mermaid
sequenceDiagram
  participant O as orchestrator
  participant L as fleet_land
  participant G as GitHub
  O->>L: fleet.py land <url>
  L->>G: pr view: MERGED, mergeCommit, headRefOid
  alt no verdict with a tree for that head
    L-->>O: nobody tested it, exit 1
  else verdict already settled
    L-->>O: same answer, no second row
  else
    L->>G: fetch the merge commit by id (failure: exit 2)
    L->>L: tree_matches, one row
    L-->>O: equal: exit 0, different: the base moved, exit 1
  end
```
A silent gh during a settle revokes `green`, but the tree stays, so a later settle still compares it.

## State of a verdict
```mermaid
stateDiagram-v2
  [*] --> green: all steps and perf pass
  [*] --> red: a step fails or a conflict
  green --> revoked: a new run starts
  red --> [*]
  revoked --> green: the new run passes
```

## Verbs (`fleet.main`)
```mermaid
flowchart TD
  A[fleet.py verb] --> K{a known verb?}
  K -->|no| E[verb list on stderr, exit 2]
  K -->|status --owner| O{fleet_status importable?}
  O -->|no| M[say so, exit 2]
  O -->|yes| P[write, print orchestrator/status.md]
  K -->|relaunch agent| R{--run?}
  R -->|no| W[say what it would do]
  R -->|yes| L[fleet_lifecycle.relaunch]
  K -->|other| D[dispatch]
```

## Decisions
- A repository is one of the fleet's when an agent's `repo`, or the origin of its `path`, is `github.com/<owner>/<repo>`; the fetch
  uses the store remote with that address.
- A lock per repository keeps two runs off the one worktree.
- "Cleaned of the last run's files" keeps `node_modules`, `.venv`, `venv` and the stack pack's dependency folders, because
  dependencies are installed there once.
- `tested` does not change `green`; a green run without a test step says so in its output.
- The definition fingerprint is `state.fingerprint` of the base's definition, the `land` list included.
- Steps run through `check.run_one`, so each has the limit of `timeout_s`; the slot is taken for the steps `land` runs, and
  `tested` is `check.tested`.

## Text
`skills/orchestrate/SKILL.md` gains step 7, "A pull request is ready", and loses `model:` and `effort:`, which lowered a session
the owner had set higher. `skills/orchestrate/references/land.md` holds the exit codes and what `land` does not stop.

## Pitfalls
| Hazard | Where | State |
|---|---|---|
| The PR's code inherits the orchestrator's identity and writes real telemetry | `fleet_land.scrubbed` | fixed, verified |
| The PR weakens the check it is judged by | `land_tree.definition_of` reads the base | fixed, verified |
| A git hook planted by an earlier run runs as the orchestrator | `land_tree.git` sets `core.hooksPath` | fixed, inferred |
| The PR's tree holds a link where the base commit is noted | `land_tree.note_base` | fixed, inferred |
| An older green verdict outlives a failed run | `fleet_land.current` revokes | fixed, verified |
| Steps run as the same OS user, so hostile code can rewrite verdicts or the store, or leave a process behind | `fleet_land.run_steps` | deferred: needs a sandbox |
| A PR into a side branch brings its own definition, is judged green, then is retargeted | `fleet_land.run`, `fleet_land.unmoved` | fixed, verified |
| A retarget after the run | GitHub pins only the head | deferred: settle reports it |
| A hung or prompting fetch holds the repository's lock | `land_tree.git` | fixed, verified |
| A forced `GIT_SSH_COMMAND` overrides the owner's `core.sshCommand` | `land_tree.ssh_env` | fixed, verified |
| A file name that is not UTF-8 jams the worktree | `land_tree.git` | fixed, verified |
| A slow ref cleanup replaces the run's answer | `land_tree.fetched` | fixed, verified |
| Another owner's PR of the same name revokes a verdict | `fleet_land.job_of` | fixed, verified |
| A killed run, or a lost store, leaves the worktree unusable | `land_tree.reuse` | fixed, verified |
| A file one PR tracked under a dependency folder reaches the next | `land_tree.forget_tracked` | fixed, verified |
| Installed dependencies can be older than the merged lockfile | `land_tree.clean` | deferred: land does not install |
| `fleet_store.ensure_store` fetches with hooks on and no deadline, so a planted `reference-transaction` hook runs | `fleet_land.run` | deferred: not this branch's file |
| A runner or config file can weaken a step with no hold | `land_holds.holds` | deferred: more holds are the owner's decision |
| A hung step holds the slot and the lock | `check.run_one` ends it at `timeout_s` | fixed, verified |
| The slot leaves `SDLC_CHECK_SLOT_HELD` in the caller's environment | `land_tree.slot` | fixed, verified |
