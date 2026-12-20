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
| fleet.json missing | push and merge denied to an agent |
| Stored alias, `remote.<r>.push`, `pushurl` or `mirror` redirect a clean-looking push | read from the clone and refused; `git config`/`remote` in the same command too |
| Remote URL rewritten by an earlier `git remote set-url` | not caught |
| A push on a later line, behind a wrapper (`timeout`, `env`), by full path, or in another agent's worktree | read command by command (shellread); the worktree must be the agent's own |
| `sh -c`, `eval`, `$(...)` | a push inside is refused |
| Piped into a shell, inline code, plumbing (`send-pack`, `subtree push`), exported variables, nested aliases, gh aliases | refused |
| A script file, or a program name held in a variable | not caught |

**Limit:** the hook reads command text, so it stops mistakes and ordinary drift, not an agent set on getting round it. Only a server-side
rule (GitHub branch protection on the base) can enforce it.

Probe (`scripts/e2e_allow.py --run`): a lease push to a throwaway local origin, without and with an allowing hook. Verdict read from the bare repo.
It has been tested only against a stub `claude`; it has not been run against the real classifier.

Open: guard.py still allows an agent's own-branch lease push (PR 19), although prompts and skills now leave it to the owner.

The new code adds no `ty` or `ruff` finding (the ratchets in `sdlc.check.json`) and runs on 3.9, so it avoids `itertools.pairwise`.
