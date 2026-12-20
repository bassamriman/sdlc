# Standing agents, step 1: read and propose

A `standing` array in `fleet.json` sits beside `agents`. Code that walks `agents` never sees it, so a standing agent cannot count toward `epic_done`, retire or the stop gate.

## Keeping it alive
`templates/standing.plist` runs `standing run` under launchd with `KeepAlive`; `fleet.py standing plist` fills it in and prints it, and the owner installs it. The connection string is read from `<root>/.sdlc/standing.env`, never written into the plist.

Not in this step: workers and the fix path, write-back, spend accounting, automatic kill-switch trips, clustering.

## Definition
`scripts/fleet_standing_config.py` parses each entry into typed values. A bad entry is skipped with a reason that never repeats the source; a misspelled gate or review value is the strict one (`merge: ask`, review required). A `supabase-sql` source names an environment variable (default `FEEDBACK_DB_URL`), never a connection string, and one `select`.

## Sources
`fleet_standing_sources.py` returns the same `Report` (id, at, target, reason, note, fingerprint, about) from both adapters; notes are cut at 2000 characters.

- `jsonl`: generic rows, or the plugin's feedback log, where resolved entries are skipped and `about` is not a target key.
- `supabase-sql`: the configured select runs through `psql`, wrapped in `row_to_json`, capped at 5000 rows, so the query should return the newest first. The session is read-only with a statement and connect timeout whatever the role allows. Admin roles (`postgres`, `supabase_admin`, `service_role`), an unset variable and a missing `psql` are refusals that name the fix. The connection string reaches `psql` as `PG*` variables; `psql` errors are reported by exit code only.

## Ledger and dedupe
`<root>/.sdlc/standing/<name>/ledger.json` maps report id to state (`seen`, `triaged`, `working`, `pr-open`, `merged`, `closed`, `proposed`) and the report's fields. Layers: a known id is never added again; an id named `Report: <id>` in an open PR labelled `standing:<name>` is `pr-open`; a report with the target key or fingerprint of a live one is `closed` with `duplicate_of`. If `gh` cannot list PRs, or the ledger is unreadable, the poll stops and nothing is triaged.

## Poll and triage
`fleet_standing.py` polls in plain Python; `gh` and `claude` run only when a report is new. New reports up to `batch`, within `items_per_day`, go to one triage session; one batch is in flight per agent. The batch closes when `digest.md` exists (`proposed` with a proposal file, else `triaged`); after 2 hours without one the session is stopped, the reports are released and tried once more. Nothing launches unless the `launch` gate is `auto` and the disk gate passes.

## Untrusted report text
Report text reaches the session only as `reports.json`, labelled quoted data; the prompt carries none of it. The session has `Read,Grep,Glob,Write` and no MCP servers, runs in `dontAsk` mode, is denied `Bash`, the web, `.env` files and edits to the repo, and gets no connection string in its environment. The isolation hook keeps its writes inside `<root>/<name>/`.

## Loop, kill switch and accounting
`fleet.py standing [status|once|run|plist]`. `run` never returns: every 30 s it re-reads `fleet.json` and polls each agent whose `poll_seconds` passed; one failure is logged and the rest go on. `fleet.py pause <name>`, `<root>/.sdlc/standing/<name>.stop` or `<root>/.sdlc/standing.stop` stop polling, stop a running triage session and release its reports without using a try.

A standing agent is not in `agents`, so waves, `epic_done`, `retire` and `prune` never see it. Its session gets no bus messages and the stop gate never nudges it: an `all` broadcast must not reach a session that reads untrusted text.

## Compatibility
Python 3.9 is supported, so `timezone.utc` and the runtime `Union` of sources keep a `noqa` naming that reason instead of the newer spelling ruff prefers.

## Review outcomes
- The ledger alone records what is in flight: a claim is saved before the session starts, so a crash waits out the 2 h limit instead of launching twice. A launch that fails gives the reports back without using a try.
- Dedupe by target or fingerprint applies while a report is being worked on, and for 14 days after it was triaged or proposed. A given-up report hides nothing.
- Only entries that parse are standing agents, so a refused one cannot shadow an epic agent of the same name.
- Outside input is bounded: ids over 64 characters are hashed, only plain ids appear in messages, a jsonl file over 20 MB is refused, and the SQL runs in one read-only transaction.

Follow-ups, not done: no retention for the ledger, batches and logs; `config.json` is written without a lock; `Poll` and `Ledger` are mutable.
