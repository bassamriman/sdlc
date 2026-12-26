# Updating the plugin and seeing which code runs

Repairs: none

## Seeing it: `fleet.py plugin`

It reads local refs and files, fetches nothing and passes no gate. It names the installed commit and its date, the merged
pull requests waiting on the origin's default branch (newest first, fifteen at most, then a number) with the age of the
last fetch, the commit each live session loaded, and what an update changes when.

A session reads skills, agents and the list of hooks when its process starts; the hooks run the scripts from the plugin
folder at every call. So the session start hook records the commit, on `startup` and `resume` only:

```mermaid
sequenceDiagram
  participant S as session start hook
  participant F as <fleet>/orchestrator/loaded/<name>.json
  participant P as fleet.py plugin
  participant L as claude agents
  S->>F: {session id, commit} (read from git's files, no git started)
  P->>L: live sessions
  L-->>P: name, folder, session id (no answer: "could not be listed")
  P->>F: record for this name
  Note over P: no record, or another session's id: "unknown"
```

| Who asks | Fleets shown |
|---|---|
| the owner's own terminal (by `caller.py`) | every fleet with live sessions |
| anybody else | the fleet in hand, or none |

## Doing it: `fleet.py plugin --update [--run]`

```mermaid
sequenceDiagram
  participant U as update (--run)
  participant G as plugin checkout
  participant T as throwaway copy
  U->>G: take the lock (held: "another update runs", stop)
  U->>G: say where an unfinished run stopped (moves nothing)
  U->>G: fit to move? (checkout, default branch, clean, nothing overlooked, nothing unfinished)
  U->>G: fetch (failed: stop), refuse commits the origin lacks
  U->>T: git archive of the new commit
  U->>T: every hook of its hooks.json, once per matched tool
  alt one fails
    U-->>U: stop, nothing moved
  else all answer
    U->>G: write journal {from, to}, then merge --ff-only --no-overwrite-ignore
    U->>G: the same hooks on the real folder
    alt one fails
      U->>G: reset --keep from (only if HEAD is `to` and still clean)
    end
    U->>G: remove journal
  end
```

```mermaid
stateDiagram-v2
  [*] --> old: nothing written
  old --> noted: journal written
  noted --> old: killed before the move; the next run says so and goes on
  noted --> half: killed while files changed; the next run says so and stops
  noted --> new: fast-forward
  new --> old: hooks fail, the same run goes back
  new --> [*]: hooks answer, journal removed
  new --> left: killed during the check after; the next run runs it, and only says
```

A trial has no `SDLC_*` or `CLAUDE*` variables, a data folder of its own with the fetch marker already there, git's
transports off, the time limit hooks.json gives each hook, and its process group is killed when the hook ends.

**The gate.** `plugin_update` is `ask` or `auto`, default `ask`, and `autopilot` leaves it `ask`. `guard.py` asks for
`fleet.py plugin` with `--run`, or with a word only the shell can tell; unattended it denies and gives the command for
the owner's terminal. `caller.py` lets only the owner and an orchestrator run it, whatever the gate says.

**Green records.** A record names no plugin version: it holds as long as the new code computes the tree and the
definition as the old code did. The update asks both, for each open clone of the fleets with live sessions, and says
how many need a new check.

**Who has older skills.** A wake that starts a stopped session loads the new ones. A message into a session that stays
running does not.

## A hook that runs while the files change

Measured: a throwaway checkout moved forth and back without pause between two commits that differ in every script, while
`PreToolUse` probes that must be denied ran four at a time. 12,000 probes, nearly all overlapping a move:

| Answer | Probes |
|---|---|
| denied, as it should | 11,707 |
| crashed with exit 2: refused | 287 (2.4%) |
| exit 0 and no denial: passed | 6 (0.05%) |

A move took 79 ms at the median and 282 ms at most. An update moves the files once (twice if it goes back), so only a
hook that starts within that time is at risk. A crash refuses (`onFailure: block` also covers other exit codes and
timeouts from Claude Code 2.1.295). A pass without a denial is not a crash, and the updater cannot close it: it needs a
change to how hooks are started, which is proposed separately.

## Pitfalls

| Pitfall | State |
|---|---|
| A later session of the same name reads an old record | fixed: the record carries the session id (`plugin_update.loaded`); verified by test |
| `clear` and `compact` would record code the session never loaded | fixed: only `startup` and `resume` record (`plugin_update.LOADS`); verified by test |
| A session name from the environment used as a file name | fixed: agent names only (`plugin_update.record_loaded`); verified by test |
| `/reload-plugins` loads newer skills and records nothing, so the list can show an older commit than the session has | deferred: no hook reports a reload; inferred |
| Session start cost | under 1 ms of import, measured with `-X importtime`; the commit is read from git's files |
| A trial starts a fetch, a notification or a process that outlives it | fixed (`plugin_update.trial_env`, `run_hook`); verified with stand-ins |
| An ignored file of the owner is overwritten by the fast-forward | fixed: `--no-overwrite-ignore`; verified by test |
| Going back over work made during the update, or by a later run | fixed: `plugin_update.go_back` checks HEAD and a clean tree; `settle` never moves; verified by test |
| The trial runs the hooks outside a fleet, so what only a fleet session runs is imported, not exercised | deferred: a failure there refuses (fails closed) and the owner's terminal can still go back; inferred |
| The trial's `python3` is the one on the PATH of whoever updates, which can differ from a session's | deferred: inferred |
| An update asked from a fleet with `plugin_update: auto` moves the code of every fleet | by the owner's choice: only a line naming the gate sets it |
| `scripts/plugin_update.py` is long | deferred: this change owns one new script |
| A hook that starts while its script is being written can pass without judging (measured above) | deferred: needs a change to `hooks.json` and a launcher, outside this change; verified |
