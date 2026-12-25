# Owner status page

The owner asks a fleet how it is doing, and each answer costs a model reading a long log. `scripts/fleet_status.py`
writes the answer to a file from what is on disk: `fleet_status.write(root)` builds `orchestrator/status.md` (read on a
phone) and `orchestrator/status.json` (same content), and returns False instead of raising.

## Freshness
- Each file goes through its own temporary file and `os.replace`.
- Every time on the page is absolute: it may be read long after it was written. The second line says what an old time means.
- `checked_at` moves on every write; `changed_at` only when a section changed.
- A section that raises says `could not be read (<kind of error>)`; the error's text is never shown.
