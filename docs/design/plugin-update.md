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

**The watcher.** It restarts itself on a new commit, so it asks first (`plugin_update.under_way`): while an update
holds the lock it neither restarts nor says anything and looks again at the next tick; a journal left with no lock held
refuses, and says so once. Its look holds the lock shared for an instant, and a starting update tries again for a second.

## A hook that runs while the files change

A hook that starts in the fraction of a second in which the files change can read a mixture of old and new code, so the
preview names an update that changes `scripts/dispatch.py` or `hooks/hooks.json` and advises a time when no agent works.

## The fleet gates read words

`guard.py` reads every `fleet.py` call of a line with the reader in `fleetenv.py`: the words as the shell would give
them to the program. A verb that the line does not spell out is held to the strictest gate. A bare force-push is refused whatever else is on the line.
Lines wrapped with a backslash are joined first, and here-document bodies are read
unless they only go to a file that nothing later names, as the commit gate reads them.

That reading only adds: a `fleet.py` call that the line shows as written is judged too, so a way of splitting words
never removes a gate.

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
| Work or a branch switch made while the new commit is tried | fixed: asked again before the move (`plugin_update.move`); verified by test |
| A hook that leaves a process holding its output stalls the update | fixed: the collection is bounded (`plugin_update.drain`); verified by test |
| The watcher restarting on a new commit before the check after the move ends | fixed: `fleet_watch.reload_if_updated` asks `plugin_update.under_way`; verified by test |
| A call to one verb using up the match another verb needs | fixed: `plugin` has its own pattern and main's is unchanged (`guard.fleet_calls`); verified by test |
| A wrapped update command read only as written | fixed: `plugin` is searched joined as well (`guard.fleet_calls`); verified by test |
| Reading a long command taking time that grows with the square of its words | fixed: one pass over the words, and a line naming neither `fleet.py` nor `plugin` is not read (`guard.fleet_at`, `guard.fleet_calls`); verified by tests that count the work |
