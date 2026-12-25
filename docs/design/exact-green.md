# A green check speaks for this exact code

## What the record binds

```mermaid
flowchart LR
  before["before the first step: tree, definition, base tip, commit tree"] --> steps[steps]
  steps --> after["after the last: tree, definition, base tip"]
  after -->|same| record[record what was taken before]
  after -->|differs| red["NOT GREEN, name what changed, record nothing"]
```

- The tree is HEAD's tree id plus every path that differs from it (both names of a rename), each as a link target, or exec
  bit and content, or a nested repository's own tree. HEAD's tree, not its commit: the same content stays green under
  another commit, and another content on a clean tree does not.
- What a step writes and git ignores is not part of the tree. A step that rewrites a tracked file turns its run red; the
  next run writes the same bytes and is green.
- The commit gate asks before HEAD moves, so it usually finds HEAD's commit and tree noted by the last check and starts
  one git process, as before. Measured: 0.6 ms more at the median. After HEAD moved it asks git for the tree once.
- The record also keeps the id of the tree a commit of everything would give (`checked_commit_tree`), built with a
  temporary index and object folder, so "HEAD's tree was tested" is one `git rev-parse` after the commit. A partial commit
  gives another id. A nested repository with changes of its own gets no id: no commit here could hold what was tested.
- Records written before this change no longer match: one new check per clone.

## One writer at a time

```mermaid
sequenceDiagram
  participant W as writer
  participant L as state.lock
  participant F as state.json
  W->>L: flock, waiting at most 5 s
  W->>F: read
  W->>F: write beside it, os.replace
  W->>L: release
```

Every change goes through `state.update`. A writer that cannot get the lock, or finds a file it cannot read, raises
`RecordError`, says so and changes nothing; only a missing file starts from `{}`. Readers take no lock: they see the old
file or the new one.

## Entity

`.sdlc/state.json` attestation keys: `checked_hash`, `checked_base`, `checked_definition`, `checked_steps`,
`checked_commit_tree`, `checked_head`, `reviewed_head`, `reviewed_tree`. Only check.py and the reviewer hook write them.
