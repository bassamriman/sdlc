# false-wakes: design record

Round 7: the fleet speaks only when there is something to say, and the owner's alarms arrive.

## Item 1: no dependency prompt without a merge dependency
A blocked agent with no gate has an empty `cannot_land_until` both when its merge dependencies landed and when it never had
any. `wake_reasons` now also asks `fleet.json` for a merge dependency. The key stays `deps:<prs>`, so a reason already
posted is not posted again.
