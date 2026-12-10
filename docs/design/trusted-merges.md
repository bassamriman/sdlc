# trusted-merges: what an unattended fleet may merge

## State: gates under autopilot
```mermaid
stateDiagram-v2
    [*] --> Autopilot: fleet.json autopilot=true
    Autopilot --> ReviewRequire: review defaults to require
    ReviewRequire --> ReviewOff: epic sets gates.review=off
```
Pitfall: an epic that sets `autopilot` and relies on the old default of no review now has `gh pr create` denied until a review of HEAD is recorded (by design; `gates.review=off` restores the old behaviour).
