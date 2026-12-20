# Last follow-ups: no lease push in a fleet, three review leftovers

```mermaid
flowchart TD
    P[git push with a force flag] --> F{fleet session?}
    F -- yes --> D[deny: merge origin/base, push normally]
    F -- no --> G[push gate: a human is asked]
    M[gh command] --> K{known gh command?}
    K -- no --> O{merge_by is agent?}
    K -- pr merge or merge API --> O
    O -- no --> X[deny]
```

| Pitfall | Handled |
|---|---|
| A lease push later in a chain or on a second line | every push in the line is checked |
| A read-only gh command read as a merge | built-in names are listed; `extension exec` still counts |
| An unknown gh word blamed on merge_by | the message says alias or extension |
| `@{u}` is set on a fresh branch, so it cannot mean "pushed" | rebase asks the publish remote with ls-remote |
| `done` asked origin in a path-cloned fleet | it asks the publish remote |
| A project's own `state.json` read as the check record | allowed only with its own folder (`data/state.json`) or name (`game_state.json`); a bare `state.json` is still denied |
