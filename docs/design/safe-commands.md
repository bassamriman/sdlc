# What an agent's command is judged by

Both safety hooks judge a shell line by its text. This makes them refuse more, on a few rules that do not depend on how a
line is spelled, and lets text that only names a gated thing through on exact whole-line shapes.

## Rows before rules
`tests/test_safe_commands.py` runs `guard.py` and `isolate.py` as the hooks do. For each change it holds the answers that must
hold and, beside them, harmless commands that must keep passing. The rows are written first; a group is marked as an expected
failure until its rule is in.

```mermaid
flowchart LR
  L[command line] --> G[guard.py: records, pushes, gates]
  L --> I[isolate.py: where it writes]
  G --> A{refused?}
  I --> A
```
