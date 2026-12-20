# check-red-main: two tests only

Test-only change, no product code. No entity, state or API change.

```mermaid
sequenceDiagram
  participant T as test_webq_hooks
  participant R as reflect.py (7-day window)
  T->>R: rows stamped now (was 2026-12-08, outside the window)
  participant S as test_status (in-process state.main)
  participant L as telemetry log
  S->>L: SDLC_DATA_DIR = temp dir (was the user's real log)
```

| Pitfall | Where | State |
|---|---|---|
| Date-bound rows expire | tests/test_webq_hooks.py rows() | fixed, verified |
| In-process call writes real telemetry | tests/test_status.py orchestrator report test | fixed, verified |
