# false-wakes: design record

Round 7: the fleet speaks only when there is something to say, and the owner's alarms arrive.

## Item 1: no dependency prompt without a merge dependency
A blocked agent with no gate has an empty `cannot_land_until` both when its merge dependencies landed and when it never had
any. `wake_reasons` now also asks `fleet.json` for a merge dependency. The key stays `deps:<prs>`, so a reason already
posted is not posted again.

## Item 2: the end of a wake fits its reason
`fleet_delivery.ending` is the one rule, used by the resume text and the bus post: a `stalled:` or `gate:` reason ends
"Then continue your brief and /sdlc:save."; any other ends "Save only if your status changed." The wake `bus.py` sends
is always for a message, so it carries the second ending. The base-moved broadcast is information and orders nothing;
`order_rebase` still orders the one agent whose open PR lacks the base. The orchestrator's wake is one command.

## Item 3: looking changes nothing
`orchestrate` marks the orchestrator's mail read only for a real step (`--run`, not the watcher's `read=False`) whose
`SDLC_AGENT_NAME` is `orchestrator`, which the launcher sets; every other caller lists it with `bus.pending`. `base.sha`
is written only on a real step, so a dry run still reports the move and the next real step still broadcasts it.
