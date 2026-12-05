# improve-gates: hooks and gates

Items 1, 18, 6 (gate part), 16 and 17 of `resources/proposal-2026-12-05.md`.

## Flow: guard.py judges a Bash command

```mermaid
sequenceDiagram
    participant H as Claude Code (PreToolUse)
    participant G as guard.py
    H->>G: {tool_input.command}
    G->>G: RELEVANT? (git|gh) else allow
    G->>G: COMMIT / PUSH / BRANCH_DELETE / PR_ACTION (GIT prefix with VALUE)
    Note over G: VALUE = one char or one quoted run per repetition:<br/>linear, no nested quantifier (was exponential on git -C long-path)
    G-->>H: exit 2 (commit blocked) / ask / deny / allow
    Note over G,H: crash or timeout blocks (fail closed)
```

## Pitfalls

| Hazard | Where | Status |
|---|---|---|
| Exponential backtracking on `git -C <long path>` hit the 30 s hook timeout and blocked the command | scripts/guard.py:16 | fixed, verified (200-char path judged under 0.1 s) |
