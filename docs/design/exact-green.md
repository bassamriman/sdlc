# A green check speaks for this exact code

## What the record binds

```mermaid
flowchart LR
  before["before the first step: tree, definition, base tip, commit tree"] --> steps[steps]
  steps --> after["after the last: tree, definition, base tip"]
  after -->|same| record[record what was taken before]
  after -->|differs| red["NOT GREEN, name what changed, record nothing"]
  steps -->|a step fails| gone["a green record of this tree is removed"]
```

- The tree is HEAD's tree id plus every path that differs from it (both names of a rename), each as a link target, or exec
  bit and content, or a nested repository's own tree. HEAD's tree, not its commit: the same content stays green under
  another commit, and another content on a clean tree does not.
- When git cannot say what the tree is, nothing is judged by it: the check is not green and the commit gate refuses.
- What a step writes and git ignores is not part of the tree. A step that rewrites a tracked file turns its run red; the
  next run writes the same bytes and is green. A new file that git neither tracks nor ignores turns it red too, and the
  message says to ignore or commit it.
- A base that moves during the run does not turn it red: in a fleet every merge and fetch moves it. The record names the
  base the steps started with, and the merge gate asks for a new check.
- A run in which a step fails removes a green record of that tree, so the gate agrees with the last answer. A run that
  was interrupted, could not start a step or got no slot removes nothing. The tree meant is the one the run started on:
  an edit from outside that makes a step fail costs one new check.
- The commit gate asks before HEAD moves, so it usually finds HEAD's commit and tree noted by the last check and starts
  one git process, as before. Measured: 0.6 ms more at the median. Two cases cost more: each changed or untracked nested
  repository takes one more `git status` (before, its content was not looked at), and a hash taken after HEAD moved since
  the last check or review asks git for the tree.
- The record also keeps the id of the tree a commit of everything would give (`checked_commit_tree`), built with a
  temporary index and object folder, so "HEAD's tree was tested" is one `git rev-parse` after the commit. A partial commit
  gives another id. It is built after the steps, only for a run that passed them. A nested repository with changes of its
  own, or a file git is told to overlook, gets no id: no commit here could hold what was tested.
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

## Checks that end and can be waited for

```mermaid
stateDiagram-v2
  [*] --> running: check.py holds running.lock
  running --> answered: writes result.json (lines, verdict, tree)
  running --> gone: killed, no result
  answered --> [*]: --wait prints it, exits with its verdict
  gone --> [*]: --wait exits 2
```

`--wait` answers the last red verdict when it was about this tree (or the run it waited for was red), 0 when the record
speaks for this tree (as checked, or committed whole since), and 2 otherwise. A call made before the other check has taken its
lock answers as if none ran.

A step ends with its limit or with the first signal (`SIGINT`, `SIGTERM`, `SIGHUP`); a signal that lands while the step
starts or is being ended waits until it is gone. Its process group is killed, and while it still runs, so are the
children `ps` still links to it. **What cannot be ended:** a child that left for its own session and whose parent has
already exited (including one left behind by a step that finished), because nothing links it to the step any more; and
anything a step started when check.py itself is killed with `SIGKILL` (a fleet's next check ends the recorded group).

A step's output is kept up to 2 MB, first and last part, with a line saying how many bytes were cut; lines of the cut
middle that say tests never loaded, or give a findings count, are kept (per pattern, the first and the last three). The
temporary file on disk is not bounded while the step runs. A perf report longer than that is cut too: with budgets set the
step is red, and `perf.py measure` records nothing.

The search of the cut middle starts and ends on whole lines, for lines up to 4 KB.

`timeout_s` may name only steps of `check` or `land`.

## Entity

`.sdlc/state.json` attestation keys: `checked_hash`, `checked_base`, `checked_definition`, `checked_steps`,
`checked_commit_tree`, `checked_head`, `reviewed_head`, `reviewed_tree`. Only check.py and the reviewer hook write them.
