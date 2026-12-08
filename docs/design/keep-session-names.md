# keep-session-names: design record

## Root cause (reproduced on Claude Code 2.1.339)

A background session's name lives in its job record (`~/.claude/jobs/<id>/state.json`: `name`, `nameSource`, `respawnFlags`).
Removing the session from the agent view (`claude rm`, or deleting it there) deletes that record; the conversation stays resumable.
`fleet.py wake` then resumed it from the id cached in `orchestrator/sessions.json` with no flags, so the new job record had
nothing saved: no `--name`, `--plugin-dir`, `--add-dir`, `--effort` or `--permission-mode`. Claude Code titled it itself (`nameSource: auto`).

| Probe | Result |
|---|---|
| stop, bare resume | same id, "woke session with its saved options", name kept |
| stop, `claude rm`, bare resume | same id, name replaced by a model title |
| stop, resume with `--name` (record exists) | forks a copy; the original is unchanged |
| stop, `claude rm`, resume with `--name` | same id, name back, `nameSource: user` |

The operator-facing version of this, with the upstream limit, is in `skills/fleet/references/fleet.md`.

## Flow: wake

```mermaid
sequenceDiagram
  participant F as fleet.py wake
  participant C as claude
  F->>C: agents --json --all
  alt session listed (job record exists)
    F->>C: --resume <id> --bg "text" (bare: any flag forks a copy)
  else listing works, session not in it
    F->>C: --resume <id> --bg --name sdlc/<epic>/<agent> + launch flags "text"
  else listing empty (claude failed)
    F->>C: --resume <id> --bg "text" (bare: an empty list proves nothing)
  end
  C-->>F: "started a copy as <id>" -> wake_now stops and removes the copy, returns False
```

## Flow: rename (a session that already lost its name)

```mermaid
sequenceDiagram
  participant H as human or orchestrator
  participant F as fleet.py rename <agent> --run
  participant C as claude
  H->>F: rename
  F->>C: agents --json --all
  alt held / busy / already named
    F-->>H: refused or nothing to do, session untouched
  else retitled and not busy
    F->>C: stop <id> (when idle), then rm <id>
    alt listing fails after rm
      F-->>H: "removal unconfirmed", not woken, exit 1
    else record gone
      F->>C: wake with launch flags -> same id, name restored
    else rm refused, still listed
      F->>C: bare wake, exit 1 "still listed"
    end
  end
```

| Pitfall | Where | State |
|---|---|---|
| a failed `claude agents` read as "no job record" would pass flags and fork | `lacks_job_record` in `scripts/fleet.py` | fixed: only a non-empty listing counts; verified by test |
| flags on a listed session fork a copy | `wake_command` | kept bare; `wake_now` already discards a copy; verified by probe |
| `claude rm` deletes the job folder, including `$CLAUDE_JOB_DIR/tmp` | `rename` | deferred: rename is explicit, never part of a routine wake; documented |
| a session busy under a model title cannot be renamed | Claude Code | upstream limit: no rename command exists; `fleet.py agents` maps it by id meanwhile |
| a refused `claude rm` would leave the agent stopped and unnamed | `rename` in `scripts/fleet.py` | fixed: it is woken bare and the command exits 1; verified by test |
| a held agent must not be restarted by a rename | `rename` | fixed: refused like wake and reset; verified by test |
| a listing that fails just after `claude rm` woke the session bare and reported a refusal | `rename_run` in `scripts/fleet.py` | fixed: not woken, "removal unconfirmed", exit 1; verified by test |
| a failed listing read as "nothing to rename", exit 0 | `unrenamable` | fixed: its own message, exit 1; verified by test |
| no lock between fleet.py processes: a wake could land between the stop and the rm of a rename | `rename_run` | deferred: seconds-wide window; the conversation is kept either way |
| the wake lists sessions again; a failure in that instant would resume bare | `wake_command` | deferred: needs a second listing failure right after a successful one; `rename` can be run again |
