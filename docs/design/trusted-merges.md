# trusted-merges: what an unattended fleet may merge

## State: gates under autopilot
```mermaid
stateDiagram-v2
    [*] --> Autopilot: fleet.json autopilot=true
    Autopilot --> ReviewRequire: review defaults to require
    ReviewRequire --> ReviewOff: epic sets gates.review=off
```
Pitfall: an epic that sets `autopilot` and relies on the old default of no review now has `gh pr create` denied until a review of HEAD is recorded (by design; `gates.review=off` restores the old behaviour).

## Flow: check and review records
```mermaid
sequenceDiagram
    participant A as agent
    participant C as check.py
    participant R as sdlc:reviewer
    participant H as reviewrec.py (SubagentStop)
    participant S as .sdlc/state.json
    participant G as guard.py / isolate.py
    A->>C: /sdlc:check
    C->>S: checked_hash = tree hash (green only)
    A->>R: /sdlc:review
    R-->>H: agent stops
    H->>S: reviewed_head + reviewed_tree
    A-xG: state.py set/reviewed, echo > state.json, Write state.json
    G-->>A: deny
    A->>G: gh pr create
    G->>S: reviewed_head == HEAD and reviewed_tree == tree?
```
Pitfalls:
| Hazard | Where | Status |
|---|---|---|
| A determined shell trick (variable-built key names) can still write state.json | scripts/guard.py RECORD_WRITE | deferred: regex guard, not a signature; signing is out of scope |
| Any finished reviewer (a refuter too) records the review, not only a clean one | scripts/reviewrec.py | deferred: the hook sees no verdict; a fix commit moves HEAD and needs a new reviewer |
| SubagentStop payload field `agent_type` | scripts/reviewrec.py | inferred, not verified against a live session |
| `state.py reviewed` and `mark-checked` removed | scripts/state.py | fixed: tests in test_gates_review.py now call reviewrec.py |
