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

## Git, and where a write lands
```mermaid
flowchart TD
  L[command line] --> S{changes a stash that worktrees share?}
  S -- yes --> D[deny: commit on your own branch]
  S -- no --> F{find that deletes or runs commands, outside or on a control folder?}
  F -- yes --> R[refuse]
  F -- no --> N{one of the exact narrowed shapes?}
  N -- yes --> M[judge the files the shape names]
  N -- no --> W[follow links for each redirect and write verb]
  W --> P{protected file, or outside the workspace?}
  P -- yes --> R
  P -- no --> M
```
- A git command that writes is judged on every repository it names (`-C`, `--git-dir`, `--work-tree`, a `cd`), on a new
  worktree's path and on a config file outside the repository. Its reading forms stay free.
- A write verb's files are judged where they land, so a bare name, a pattern, a `..` in the middle and a link count. A link
  that is only removed or moved counts as itself.
- Protected: anything in `.git`, Claude's settings and the records; a removal also covers the control folders themselves and
  anything that holds the repository the command runs in.

Still not judged: files named only through a variable nobody set, through `xargs`, or by another program's own options.

## Pushes, and text that only names things
```mermaid
flowchart TD
  L[command line] --> T{wholly a grep, echo or bus message?}
  T -- yes --> P[passes]
  T -- no --> C{wholly one commit with its message?}
  C -- yes --> K[commit gate only]
  C -- no --> F{any push on the line forces?}
  F -- yes --> D[deny]
  F -- no --> O{orchestrator, and a push that writes the base, or may?}
  O -- yes --> D
  O -- no --> G[gates, asked over every push]
```
- A force is `--force` in any accepted prefix, `-f` alone or among short flags, or a `+` before a refspec, quoted or not.
  `--follow-tags` and `--format=` are none.
- For the orchestrator a push that writes the base branch is refused, and so is one whose destination cannot be told: no
  refspec while on the base or tracking it, every-branch options, a pattern or a variable as a destination, an alias.
- The text shapes allow no redirect, no substitution and a pipe only into `head`, `tail` or `wc`.

## Proof
A list of hostile lines, run through old and new hooks with real effects: no hole, nothing newly passing. Every line newly refused writes
into another clone, the session's own control files, or through a link. Hook time through the dispatcher stays within 5 ms of
the old median.

## Reading the command as the shell does
- A `#` inside a word starts no comment.
- A denial on a line wins over a question about an earlier part of it.
- Expansion is bounded: of very many matched files only links and control names are judged, and more brace words than that are
  judged as the whole disk.
- A line may read the review hook with `ls`, `head`, `tail`, `wc`, `grep`, `cat` and `sed -n N,Mp`, piped into the same and
  `cut`, also after a quoted heredoc into a `.md` or `.txt` file that is no record.
- The force test reads every push twice, as written and with continued lines joined, so a join cannot hide one.
- A push as written runs to its first newline that no backslash continues.
- An `rsync` exclude, name or pattern, counts only ahead of every rule that could bring a file back.
- A remote delete is also looked for in the first push up to its next operator, across newlines.

## Everyday lines
- A name the line assigns once, unconditionally, to a plain value (or one under `$CLAUDE_JOB_DIR`) is judged by its value. Any
  other name is left as written; a verb added here is not refused only because its place has such a name.
- `git fetch` writes only when a refspec or a flag reaches beyond the remote refs, which all worktrees share.
- The source-edit rule sees the git verbs that edit source files, not `fetch`, `add` or `stash`.
- In a shared repository only `pop`, `drop`, `clear`, `branch` and an `apply` without a full object id are refused: a push loses
  nothing. This replaces the earlier refusal of `push` and of a bare `git stash`.
- Redirect signs are read from the masked line, so a quoted one stays part of its word.
- A `find` whose every action only reads may start anywhere.
- Deferred: other tools that write (archivers, sorting and splitting into a file, argument runners, loops) are not judged by
  where they land.
- A name the shell sets itself, and values that grow each other past a cap, are left as written.
- A fetch is read to the end of its command, and only listed flags count as reading.
