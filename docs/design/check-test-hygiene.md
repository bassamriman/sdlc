# check-test-hygiene: tests only

No product code, entity, state or API change.

```mermaid
sequenceDiagram
  participant H as test_0hermetic (imported first)
  participant C as child process without SDLC_DATA_DIR
  participant L as telemetry log
  H->>H: HOME = scratch folder
  C->>L: writes under the scratch HOME, never the developer's
  participant W as watcher test
  participant F as fleet_watch
  W->>F: replace fleet_watch.time only (was the global time.sleep), no real session listing
```

| Pitfall | Where | State |
|---|---|---|
| Timing rows in the real log | tests | fixed, verified |
| Global sleep patch ran out of ticks under load | test_fleet_slices.py, test_fleet_ops.py | fixed, cause inferred; watcher code is not at fault |
| A module run alone without the import is not sandboxed | tests | deferred |
