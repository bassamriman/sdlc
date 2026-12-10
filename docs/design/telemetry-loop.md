# telemetry-loop

Goal: the usage log can judge the plugin by its own results (plan phase 5).

```mermaid
sequenceDiagram
  participant CC as Claude Code
  participant R as record.py
  participant L as usage.jsonl
  CC->>R: PostToolUse (call succeeded)
  R->>L: cmd/skill ok=true
  CC->>R: PostToolUseFailure (call failed)
  R->>L: cmd/skill ok=false
```

Root cause of "0 of 24,705 commands failed": Claude Code fires PostToolUse only for calls that succeed and its Bash response carries no
exit code, so `outcome()` could only ever say true. Failures arrive as PostToolUseFailure, which no hook listened to.

| Pitfall | Where | Status |
|---|---|---|
| PostToolUseFailure payload shape assumed (tool_name, tool_input, error) | scripts/record.py outcome() | inferred; only the event name is relied on |

## Fleet prompts and attribution

```mermaid
flowchart LR
  P[UserPromptSubmit] --> Q{prefix Fleet:, Fleet orchestrator:, You are fleet agent, You are the orchestrator?}
  Q -- yes --> F[intent by=fleet]
  Q -- typed /sdlc:verb --> S[skill by=human]
  Q -- no --> H[intent by=human]
```

Every row also carries `agent` and `epic` from SDLC_AGENT_NAME and SDLC_EPIC when set, so reflect can attribute wakes and human prompts.
`tests/test_scripts.py` TelemetryIntentTests: the assertion that a Fleet prompt records nothing now asserts `by == "fleet"` (the behaviour this slice replaces).

| Pitfall | Where | Status |
|---|---|---|
| a human running `fleet.py wake <agent> <custom text>` is logged as fleet only when the text starts with "Fleet"; other custom text stays human | scripts/record.py AUTOMATED | deferred, cannot be told apart from a typed prompt |

## Resolved feedback

```mermaid
stateDiagram-v2
  [*] --> open: record.py feedback
  open --> resolved: record.py resolve id PR-or-commit (appends a resolution row)
  resolved --> [*]
```

feedback.jsonl stays append-only. An entry's id is `sha1(ts + text)[:8]`, computed on read, so the 12 existing entries are closable without rewriting.
reflect lists open entries by default and reads the whole feedback log (an open entry from last month must still show); `--all` adds resolved ones.

| Pitfall | Where | Status |
|---|---|---|
| feedback was read through the 5,000-row tail, so old open entries could drop out | scripts/reflect.py read() | fixed, verified |
| resolving an unknown id would write an orphan row | scripts/record.py resolve() | fixed, verified |

## Window and fleet split

```mermaid
flowchart LR
  U[usage.jsonl] -->|ts within --days, default 7| W[rows]
  W -->|--fleet cwd| F[rows of one project]
  F --> S[summary: skills, failures, by_fleet per cwd]
  FB[feedback.jsonl] -->|never windowed| S
```

`read(log, days=None)` windows by timestamp, not row count (5,000 rows were about two days of fleet traffic); `main` applies the 7-day default.
"Fleet" is the row's `cwd` basename, the project a fleet works in; rows from before this branch have no agent field, only cwd.

| Pitfall | Where | Status |
|---|---|---|
| a 5,000 row tail hid everything but the busiest fleet's last two days | scripts/reflect.py read() | fixed, verified |
| the default window sits in main, not read(), so existing reflect tests with fixed old timestamps keep their meaning | scripts/reflect.py | by design |

## Mission metrics

```mermaid
sequenceDiagram
  participant A as agent session
  participant H as hooks
  participant L as usage.jsonl
  participant R as reflect.py
  A->>H: writes .sdlc/context.md (Status)
  H->>L: kind=status agent status (notify.py)
  A->>H: gh pr create
  H->>L: kind=pr event=open (prlink.py)
  A->>H: /sdlc:pr done
  H->>L: skill sdlc:pr args=done
  R->>L: mission(): merged, interventions, blocked minutes, wakes, open to merge
```

| Measure | Definition |
|---|---|
| merged PRs | `sdlc:pr done` runs that did not fail (the skill runs only after a merge) |
| human interventions | rows `by: human` carrying an `agent`, so a prompt typed inside a fleet session; divided by merged PRs |
| blocked on a human | from a `blocked` status to that agent's next human row or non-blocked status |
| wakes per agent | `by: fleet` prompts per agent, launch prompts excluded |
| PR open to merge | each opened PR to the same agent's next merged-PR row; median and each |

| Pitfall | Where | Status |
|---|---|---|
| rows written before this branch have no `agent`, so history before it yields no mission numbers | scripts/reflect.py mission() | deferred, the data was never recorded |
| a PR merged by the owner without the agent running `pr done` is not counted | scripts/reflect.py mission() | deferred; every agent is told to run it |
| a hook failing to record must not break the report | scripts/notify.py main() | fixed, try/except around record |

## Version drift

```mermaid
flowchart LR
  S[SessionStart session.py] --> D[drift.line: git rev-list --count HEAD..@upstream, local refs]
  D -->|n > 0| P[print: plugin is n commits behind]
  S --> R[drift.refresh: detached git fetch, at most hourly via plugin-fetch.at]
```

Version is 0.2.0 and CHANGELOG.md covers PRs 1 to 8 (0.1.0) plus this branch (0.2.0). A test pins that the changelog names the current version.

| Pitfall | Where | Status |
|---|---|---|
| the line reflects the last fetch, so it can lag one hour behind origin | scripts/drift.py refresh() | accepted: session start must not wait on the network |
| a checkout with no upstream or outside git prints nothing | scripts/drift.py behind() | fixed, verified |
| another agent bumping the version in a parallel PR will conflict on plugin.json and CHANGELOG.md | .claude-plugin/plugin.json | deferred, the second PR to merge rebases |

## Review fixes (wrap)

| Pitfall | Where | Status |
|---|---|---|
| `--fleet` dropped status and pr rows, which had no cwd | scripts/record.py on_status, on_pr | fixed, verified |
| one blocked spell counted once per save | scripts/reflect.py mission() | fixed, verified (one open spell per agent) |
| merges overcounted: repeat `pr done`, sessions outside a fleet | scripts/reflect.py mission() | fixed, verified (one per agent and PR url); a `done` run that found the PR not merged still counts, deferred |
| session start crashed when git or the data folder was unusable | scripts/session.py | fixed, guarded |
| drift judged a parent repo when the plugin sits in a cache folder | scripts/drift.py behind() | fixed, verified (toplevel must equal the plugin root) |
| prlink aborted before its context when recording failed | scripts/prlink.py | fixed, guarded |
| a timestamp with no timezone crashed the window compare | scripts/reflect.py well_formed() | fixed, verified |
| `--days abc` crashed reflect | scripts/reflect.py window_days() | fixed, verified |
