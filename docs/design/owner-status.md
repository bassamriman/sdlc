# Owner status page

The owner asks a fleet how it is doing, and each answer costs a model reading a long log. `scripts/fleet_status.py`
writes the answer to a file from what is on disk: `fleet_status.write(root)` builds `orchestrator/status.md` (read on a
phone) and `orchestrator/status.json` (same content), and returns False instead of raising.

## Freshness
- Each file goes through its own temporary file and `os.replace`.
- Every time on the page is absolute: it may be read long after it was written. The second line says what an old time means.
- `checked_at` moves on every write; `changed_at` only when a section changed.
- A section that raises says `could not be read (<kind of error>)`; the error's text is never shown.

## Waits on you
Oldest first, one command or question per line, at most twelve.

| Source | Read from | Command on the line |
|---|---|---|
| untrusted folders | `orchestrator/untrusted.json` | `fleet.py trust --run`, in the owner's terminal |
| refused launch | `orchestrator/launch.refused` (first line) | the one the refusal names |
| saved gate | the agent's `**Status**: blocked:<gate>` | `claude attach <id>` |
| stall | `orchestrator/stalls.json` | attach, or `fleet.py wake <name> --force-restart --run` |
| ended turn | a listed row that is `idle` and `blocked`, not explained by the saved status | `claude attach <id>` |

- One line per agent: a gate hides its stall, and either hides its ended turn.
- The section lives in `scripts/fleet_status_waits.py`; the page module would otherwise pass the fleet's 300-line limit.
- A source can outlive the fix, so it is checked against what else is on disk: a folder marked trusted since is
  dropped, a free-space refusal is dropped once there is room, and a stall is dropped when the listing shows the
  session in another state (with no listing, or an empty one, it stays: an empty listing may be a failed one).
- A repository whose tip no sweep has recorded is said under the merges, so its silence is not read as none.
- Lines about what could not be read count against the section's twelve, so the page fits 60 lines.
- `launch.refused` is shown only when it is one of the plugin's own sentences: a session that can write the file must
  not be able to put a command of its own on the page.
- No subprocess is run to match an untrusted folder to an agent: a hung `git` would stop the watcher.
- An unreadable agent is named and the others stay; while anything is unreadable, first-seen times are kept.
- The sources carry no lasting time, so `status.json` keeps under `since` the earliest time each line was given.
- A row's `state` is known from documentation only: any other value adds no line and removes none.
- A failed listing says `sessions could not be listed`; an unreadable source says so and the others stay.

## Who does what
The **saved** status, read from disk (`fleet_state.agent_saved`), with the link the pull request hook saved for that
agent and the time the agent last saved. Asking GitHub what is true now would be a network call, so
`fleet_core.read_status` is not used; when `merges.recent` lists the link, `PR merged` is added after the saved status
and never replaces it, because a link saved for earlier work lingers. Done agents share one line.

## Health
Only what is true now: a watcher in `watch.pid` that is not alive; a plugin checkout behind its origin
(`drift.line`, local refs, no fetch); free disk under 1.5 times the launch floor (`fleet_disk.free_bytes` and `limit`,
never `warning`, which uses up the watcher's alarm).

## Cost and safety
One write makes no network, `gh`, login or model call, lists sessions once and reads no bus message. The page shows
names, states, counts, times and links: a status outside the known words reads `unknown`, a link that is not a pull
request URL is dropped, and the reason inside a stall key is never shown. It fits 60 lines for 20 agents.

| Pitfall | Where | State |
|---|---|---|
| free-text saved status quoted on the page | `fleet_status.py:shown_status` | fixed, verified |
| `read_status` calling `gh` on every write | `fleet_status.py:agent_lines` | fixed, verified |
| one unreadable agent or source hiding the rest | `fleet_status.py:agent_lines`, `fleet_status_waits.py:gather` | fixed, verified |
| a command planted in `launch.refused` | `fleet_status_waits.py:refused_items` | fixed, verified |
| a solved wait still listed | `fleet_status_waits.py:untrusted_items`, `refused_items`, `stall_items` | fixed, verified |
| a repeat stall the watcher holds back for an hour is missing | `fleet_watch.py:stall_alarms` | deferred: the watcher is not this branch's file |
| two writers at once can leave the older page until the next tick | `fleet_status.py:write` | deferred: heals within a minute |
| `blocked:merge` still asks after the merge, until the agent saves | `fleet_status_waits.py:gate_items` | deferred: the agents section says `PR merged` |
| a session's `state` meaning something else than documented | `fleet_status.py:session_items` | deferred: untested on a real machine |

## Merged in the last 24 hours
From `merges.recent` (the ledger on disk), ten lines then `and N more`. With no ledger the section says the list is
not available, so that it never reads as "nothing merged".

```mermaid
sequenceDiagram
    participant C as watcher or fleet.py
    participant S as fleet_status.write
    participant D as disk
    participant A as claude agents
    C->>S: write(root)
    S->>D: saved statuses, orchestrator files, merge ledger
    S->>A: one session listing
    A-->>S: rows, or nothing (said on the page)
    S->>D: status.json, status.md (temporary file, then os.replace)
    S-->>C: True, or False when it could not
```
