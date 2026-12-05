# improve-fleet: design record

## Flow: orchestrate launch and status

```mermaid
sequenceDiagram
  participant O as orchestrate
  participant L as launched.json
  participant S as session_state
  participant A as agent clone
  O->>S: session of each READY agent
  O->>L: read recorded names
  Note over O: launch if never recorded, or recorded but session absent and status not-started
  O->>A: claude --bg (only with --run)
  A-->>O: exit code
  Note over O,L: record the name only when run and exit 0 (was: always, even on a dry run)
  O->>A: read_status: context.md status, state.json pr_url
  Note over A: pr_url with in-progress or not-started reads as pr-open (was: only after the agent saved)
```

## Flow: messages

```mermaid
sequenceDiagram
  participant S as sender bus.py send
  participant R as recipient session
  S->>S: append to own outbox
  S-->>R: fleet.py wake (detached)
  R->>R: nudge hook prints and marks unread on the next prompt
  Note over S,R: no SendMessage doorbell (removed); the launch prompt no longer says to run bus.py inbox
```

## Pitfalls

| Hazard | Where | Status | Evidence |
|---|---|---|---|
| watcher leaked when orchestrator folder missing | fleet.py start_watch | fixed | verified, test WatchStart |
| dry run or failed launch blocks agent forever | fleet.py launch_new | fixed | verified, test LaunchedRecord |
| open PR keeps dependants blocked | fleet.py read_status | fixed | verified, test PrOpenFromState |
| skills/load tells agents to run bus.py inbox | skills/load/SKILL.md | deferred, not owned | verified |

## Flow: follow-up PR, sessions by id, behind_base

```mermaid
sequenceDiagram
  participant O as orchestrate / status
  participant C as .sdlc/merged cache
  participant G as GitHub
  O->>C: read cached PR url
  alt equals the current pr
    C-->>O: merged (permanent)
  else different or missing
    O->>G: gh pr view current pr
  end
  O->>O: status: sessions.json id -> listed title (shown beside the agent)
  O->>O: behind_base: git fetch; origin/base ancestor of HEAD? else report "rebase and recheck before merge"
```

| Hazard | Where | Status | Evidence |
|---|---|---|---|
| follow-up PR read as merged from the old cache | fleet.py merged_on_github | fixed | verified, test FollowUpPr |
| two green PRs break the base together | fleet.py behind_base | report only; GitHub branch protection enforces | verified |
| renamed session unidentifiable | fleet.py status_report | fixed, by id | inferred |

## Review follow-up

| Hazard | Where | Status | Evidence |
|---|---|---|---|
| URL in context.md or a merged old PR lifted a working agent to pr-open then done | fleet.py read_status | fixed: lift needs the hook's state.json pr_url and no merged marker for it | verified |
| failed `claude agents` listing relaunches a live agent | fleet.py is_lost | fixed for an empty listing | verified |
| a just-launched session not yet listed was relaunched | fleet.py is_lost | fixed: 5 minute grace from orchestrator/launched_at.json | verified |
| behind_base fetches into live clones serially | fleet.py contains_base | partly fixed: timeouts, option guard, skipped on dry runs; ls-remote sha would avoid writes (deferred) | verified |
| start_watch is check-then-spawn | fleet.py start_watch | deferred | verified |
| lifted pr-open then read done then flipped back to in-progress | fleet.py read_status | fixed: only a saved pr-open is checked against GitHub | verified |
| is_lost evaluated for every launched agent, listing without timeout | fleet.py launch_new, listed_sessions | fixed: ready agents only, 30s timeout | verified |
| epic name with a slash widens the session-name prefix | fleet.py bootstrap | fixed: name must match letters, digits, dot, underscore, dash | inferred |
| fresh clone launched days after init may start on a stale base | launch prompt | deferred: item 7 approves init only; base_moved and behind_base cover it | inferred |
