# Standing agents, step 1: read and propose

A `standing` array in `fleet.json` sits beside `agents`. Code that walks `agents` never sees it, so a standing agent cannot count toward `epic_done`, retire or the stop gate.

## Definition
`scripts/fleet_standing_config.py` parses each entry into typed values. A bad entry is skipped with a reason that never repeats the source; a misspelled gate or review value is the strict one (`merge: ask`, review required). A `supabase-sql` source names an environment variable (default `FEEDBACK_DB_URL`), never a connection string, and one `select`.
