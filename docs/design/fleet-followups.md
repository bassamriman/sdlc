# Fleet follow-ups to "fully auto"

```mermaid
flowchart TD
    P[agent: git push / gh pr merge] --> A{fleet agent session?}
    A -- no --> G[gates as before]
    A -- push --> T{own branch, publish remote, own clone?}
    T -- no --> D[deny]
    T -- yes --> G
    A -- merge --> M{merge_by is agent?}
    M -- no --> D
    M -- yes --> G
```

| Pitfall | Handled |
|---|---|
| Bare `git push` follows config, not the command | denied; the message names the form |
| `-C`, `cd`, `-c`, a git directory variable move the push elsewhere | refused unless it resolves to the agent's clone |
| `--all`, `--mirror`, `--tags`, `--repo` widen the target | flags are a whitelist |
| `merge_by` misspelled | reads as orchestrator |
| fleet.json unreadable | push and merge denied |
| fleet.json missing | neither rule applies, as with the env gate fallback |
| Remote URL rewritten by an earlier `git remote set-url` | not caught: the guard reads the command, not remote config |
| `sh -c 'git push ...'` or a script | not caught, like the other gates |

Probe (`scripts/e2e_allow.py --run`): a lease push to a throwaway local origin, without and with an allowing hook. Verdict read from the bare repo.
It has been tested only against a stub `claude`; it has not been run against the real classifier.

Open: guard.py still allows an agent's own-branch lease push (PR 19), although prompts and skills now leave it to the owner.
