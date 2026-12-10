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
| `python -c` calling state.mark_checked, or editing state.json with checked_base | scripts/guard.py RECORD_WRITE | fixed in review: patterns built from state.RECORDS, function names denied; naming a key in grep, a commit message or a test filter stays allowed |
| `python -c` calling state.mark_checked (also aliased), a forged payload piped to reviewrec.py, edits naming checked_base | scripts/guard.py RECORD_WRITE, CODE_FORGE | fixed in review: patterns built from state.RECORDS; direct reviewrec.py runs and any python/node/perl code naming state, .sdlc or a record key are denied; grep, commit messages and test filters stay allowed |
| Any command that names reviewrec.py other than a plain read (cat, grep, git add) is denied; any bare `state.json` mention stays allowed | scripts/guard.py READING_HOOK, STATE_FILE | fixed in fourth review: STATE_FILE alternation grouped, run forms (`./`, `sh -c`, `uv run`) covered |
| A command naming reviewrec.py ran it (`rg --pre`, `sed e`) or a plain chain of reads was denied | scripts/guard.py only_reads_the_hook | fixed in fifth review: each `&&`/`;` segment must be a plain read or commit (no rg, no sed); heredoc bodies and `2>&1` are ignored |
| A computed path or split string can still write state.json | scripts/guard.py | deferred: regex guard, not a signature; an HMAC needs a key outside a same-user agent's reach; raised with the orchestrator |
| isolate.py's write-target scan misses a bare relative `.sdlc/state.json` | scripts/isolate.py RELATIVE | deferred: guard.py covers the write shapes; Write and Edit are protected |
| A reviewer told to reply OK still records a review | scripts/reviewrec.py | deferred: needs a verdict format in the reviewer's final message, unverified in the hook payload |
| Rebase order resent every step while the agent was busy | scripts/fleet.py order_rebase | fixed: message once per tip, only the wake retried |
| Any finished reviewer (a refuter too) records the review, not only a clean one | scripts/reviewrec.py | deferred: the hook sees no verdict; a fix commit moves HEAD and needs a new reviewer |
| SubagentStop payload field `agent_type` | scripts/reviewrec.py | inferred, not verified against a live session |
| `state.py reviewed` and `mark-checked` removed | scripts/state.py | fixed: tests in test_gates_review.py now call reviewrec.py |

## Flow: behind the base
```mermaid
sequenceDiagram
    participant O as orchestrate step
    participant B as bus
    participant A as agent (pr-open)
    participant G as guard.py
    O->>O: behind_base (branch lacks origin/base tip)
    O->>B: once per base tip: rebase, /sdlc:check, /sdlc:save pr-open
    O->>A: wake
    A->>A: /sdlc:rebase, /sdlc:check (records checked_base = tip)
    A->>G: gh pr merge
    G->>G: branch contains tip and checked_base == tip? else deny
```
Pitfalls:
| Hazard | Where | Status |
|---|---|---|
| The orchestrator's own `gh pr merge` is not judged: its clone is not the PR's branch | scripts/guard.py behind_base | deferred: the orchestrator merges only agents it reported green; behind agents are ordered to rebase first |
| origin/base is a local ref; a stale fetch hides a moved base | scripts/guard.py behind_base | deferred: orchestrate fetches before reporting, guard does not (30 s hook budget) |

## State: init on an unrecognised repo
```mermaid
stateDiagram-v2
    [*] --> Generic: no marker matches
    Generic --> Runnable: Makefile has a test target (commands.test = make test)
    Generic --> DocsOnly: otherwise (stack.json mode = docs-only)
    DocsOnly --> Runnable: owner adds a command and drops mode
```
Pitfall: docs-only passes check, so a repo that later gains code but keeps `mode` never runs tests (deferred: init reports the mode on every run and check prints DOCS-ONLY each time, so it stays visible).
