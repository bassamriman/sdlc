# fleet-storage: design record

Problem: every agent carried its own git history and `node_modules`; 14 GB for one 10-agent fleet, and a full disk on 2026-12-08.

## Probe (Claude Code 2.1.353)
- `claude --bg` launches in a linked worktree of a trusted repository with no trust entry of its own; an untrusted plain repository is refused even under a trusted parent folder.
- Every worktree reads the **main repository's** `.claude/settings.local.json`, and it wins over the worktree's own. With no such file there, the worktree's own applies.

## Layout (before and after)
```mermaid
flowchart LR
  subgraph before
    A1["a/repo: history + node_modules"]
    B1["b/repo: history + node_modules"]
  end
  subgraph after
    S[".sdlc/repos/name-hash: history, HEAD detached, no local settings"]
    D[".sdlc/deps/lockfile-key"]
    A2["a/repo worktree"] --> S
    B2["b/repo worktree"] --> S
    D -. "cp -c (copy on write)" .-> A2
    D -. "cp -c" .-> B2
  end
```

## Flow: prepare one agent
```mermaid
sequenceDiagram
  participant I as fleet init
  participant S as store
  participant W as workspace
  participant D as deps
  I->>S: create or fetch
  I->>S: worktree add -b branch
  alt add fails (branch taken) or "workspace": "clone"
    I->>W: clone --reference store
  end
  I->>W: pin settings, exclude .sdlc
  alt shared snapshot for this lockfile
    D->>W: cp -c
  else
    I->>W: run install
    opt failed
      I->>W: remove half directory, report
    end
    W->>D: publish snapshot (staged, then renamed)
  end
```

## State of a workspace
```mermaid
stateDiagram-v2
  [*] --> present: init
  present --> present: done but unmerged, unpushed, busy, or cleanup=ask (listed)
  present --> reaped: saved done, merge confirmed, nothing unpushed, cleanup=auto
  reaped --> present: reset
  present --> removed: retire --delete-clone (clone_delete gate)
```
A reaped agent still reads `done` from `orchestrator/reaped.json`; its `.sdlc/` is kept in `.sdlc/archive/<agent>/`; its branch stays in the store.

## API (`fleet.py`, `fleet.json`)
| Command | Writes | Gate |
|---|---|---|
| `du` | telemetry only | none |
| `cleanup [--run]` | done worktrees, unused installs | cleanup |
| `sweep [--days n]` | nothing | none |
| `migrate [--run]` | converts full clones | clone_delete |
| `deps [--run]` | installs, drops unused keys | none |

`limits.free_gb` (default 20) refuses `launch`, `orchestrate` launches and `up`; `limits.disk_gb` caps the fleet; an unreadable disk refuses. `workspace: "clone"` and `deps` (a list, or false) override the defaults.

## Pitfalls
| Hazard | Where | Status |
|---|---|---|
| A settings file in the store would override every agent's pins | `scripts/fleet_store.py` | fixed: store is created by the fleet and never pinned (verified by probe) |
| "Always allow" in an agent session may write that file; whether it then hides worktree env is unknown | `scripts/fleet_store.py` | deferred, inferred: launch and wake also pass env inline |
| A branch checked out in the store blocks agents | `fleet_store.ensure_store` | fixed: detached, local default deleted |
| `git stash` is shared by all worktrees of a store | store | deferred: agents do not stash; stated here |
| `pr done` cannot `git switch <base>` in two worktrees | `skills/pr/SKILL.md` | fixed: detach at `origin/<base>` |
| Migrating moves the clone's session into an untrusted store until trusted once | `fleet_migrate.migrate` | deferred: the report prints `trust_once` |
| `deps --run` replaces a shared dependency folder under a running agent | `fleet_deps.provide` | deferred: run it between turns |
| The free-space gate counts the volume of the fleet root only | `fleet_disk.free_bytes` | deferred |
| Removing a worktree also removed the agent folder, with its bus outbox and notes | `fleet_store.remove_workspace` | fixed (review) |
| Automatic cleanup dropped ignored files such as `.env` | `fleet_reap.remove` | fixed: copied to `.sdlc/archive/<agent>/ignored/` |
| Migration renamed a clone under a live idle session, lost tags, or skipped clones of different ages | `fleet_migrate` | fixed (review) |
| An agent name or `deps` path could point outside its folder | `fleet_core.checked`, `fleet_deps.inside` | fixed (review) |
| `deps --run` was ungated | `guard.fleet_gate` | fixed: `launch` gate |
| Tags, notes and branches are moved by migration; the old reflog is not | `fleet_migrate.take_branches` | deferred |
| Several agents fetching one store can contend for ref locks | store | deferred, inferred |
| `retire --delete-clone` on a full or cleaned clone deleted the outbox | `fleet_store.remove_workspace` | fixed (review): only the workspace goes |
| Patterns only a clone ignored were lost on migration | `fleet_migrate.take_excludes` | fixed (review) |
| `fleet_waves.py` passed 300 lines on merging main | `scripts/fleet_refusals.py` | fixed: refusal reporting moved there |
| A disk refusal was silent on the unattended path | `fleet_waves.refused_launch` | fixed (orchestrator review): in the step result, owner told once per episode |

## Follow-ups
- A wake or message to an agent whose worktree was cleaned has no folder to run in; the route today is `fleet.py reset <agent>` (wake belongs to lifecycle).
- Local git config of a migrated clone is not carried; `migrate` says so.
- Done after PR 20: a new or migrated store is marked with `trust.mark_new` when the owner trusted the fleet; trust keys on the store, so its worktrees read as trusted. `trust_once` remains for an untrusted fleet.
