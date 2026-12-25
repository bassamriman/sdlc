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

## What an agent is gated by
- The names of the records, the fleet's config and Claude's settings are matched with case ignored, as the disk reads them.
- Code that moves a file with one argument counts as a write. A string's two-argument `replace` does not.
- A line reads the review hook only when each of its commands reads. A newline separates commands, a heredoc gives up its body
  and keeps the rest of its opening line, and what an unquoted delimiter leaves running is judged too.
- The Python shape follows a `cd` only into an existing folder written with `./` or as an absolute path.
