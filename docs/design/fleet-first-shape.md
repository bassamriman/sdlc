# fleet-first-shape

Makes the plugin's shape match its mission: docs lead with the fleet, agents are sent to clarify and debug, and `fleet.py` is split into modules.

## Flow: launch prompt (changed)

```mermaid
sequenceDiagram
    participant O as orchestrator
    participant L as fleet_launch.launch_command
    participant A as agent session
    O->>L: launch <agent>
    L->>A: prompt: init, load or orient, then clarify if the brief is ambiguous, debug on an unclear failure
    A-->>O: questions from clarify over the bus
    Note over A: a failed check or test goes to /sdlc:debug, not a blind retry
```

## Modules (before: one 1,365-line fleet.py)

```mermaid
flowchart TD
    fleet[fleet.py: main, dispatch, report, re-exports] --> view[fleet_view]
    fleet --> watch[fleet_watch]
    fleet --> lifecycle[fleet_lifecycle]
    fleet --> waves[fleet_waves]
    view --> waves
    watch --> waves
    waves --> launch[fleet_launch]
    waves --> clean[fleet_clean]
    lifecycle --> clean
    lifecycle --> launch
    launch --> sessions[fleet_sessions]
    clean --> sessions
    waves --> sessions
    sessions --> core[fleet_core]
```

Every function moved unchanged; `fleet.py` re-exports each name so `import fleet` and the command line behave as before. Tests that patch a fleet function use `tests/fleetpatch.py`, because each module binds the names it imports.

## Pitfalls

| Hazard | Where | Status | Basis |
|---|---|---|---|
| A patch of `fleet.<name>` misses callers in other modules | tests | fixed: `fleetpatch.patch` patches every binding | verified |
| Import cycle between modules | fleet_* | fixed: layered order above, no module imports upward | verified |
| Scan findings on moved functions (length, params) | fleet_* | deferred: behaviour must stay unchanged in this move | verified |
| `__file__` meant fleet.py when `start_watch` spawned the watcher; in fleet_waves.py it spawned a process that exited at once | fleet_waves.py `start_watch` | fixed: spawns `fleet.py`; test asserts argv | verified by review, then by a failing test |
