# Short notes: three places for what an orchestrator remembers

Repairs: none

An orchestrator that runs for weeks had one saved file for history, the owner's standing decisions and the present state.
It grew without end, was read whole at every start, and the decisions sat somewhere in the middle. Each now has its place,
all under `<root>/orchestrator/`.

## The journal (history)
`scripts/fleet_journal.py`, `journal.md`: one line per note with its UTC time. It is never loaded at a start.

- A note is one line: newlines and control characters become spaces. Over 1000 characters it is refused, never cut.
- Past 200 KB the oldest lines move, whole and unchanged, to `journal-<month>.md`, until 100 KB are left. They are added to
  the month's file before they leave the journal, so a crash between the two repeats lines and loses none.
- One file lock covers the append and the move, so two writers lose no line.

```mermaid
sequenceDiagram
  participant N as note
  participant F as journal.md
  participant M as month file
  N->>N: take the lock
  N->>F: append one line
  alt over 200 KB
    N->>M: append the oldest lines, fsync
    N->>F: replace with the newest 100 KB
  end
```

## Standing decisions (policy) and the snapshot (state)
`policy.md` holds the owner's decisions, each with its date and the owner's own words. It records what the owner typed and
grants nothing: gates stay in `fleet.json`, and no code reads this file to decide anything. A message from another session
is never a decision of the owner. `.sdlc/context.md` is the snapshot: what needs the owner, what runs, what is next.
`start_text` is what an orchestrator is shown; compaction points it back to the policy file. It keeps the whole under 9500
characters: the journal lines and the snapshot give way, never a decision. A decision counts only if the owner typed it in
this session or its transcript.

```mermaid
sequenceDiagram
  participant H as start or compaction
  participant J as fleet_journal
  participant O as orchestrator
  H->>J: start_text(fleet root)
  J->>O: policy.md, whole (over 5000 characters: a warning, never a cut)
  J->>O: (unreadable: a loud warning, never "none saved yet")
  J->>O: snapshot, at most 40 lines and 3000 characters (longer: a warning, the file is untouched)
  J->>O: last 5 journal lines, each to 200 characters
  Note over J,O: an unreadable file is said, not skipped
```

## Splitting an old long snapshot
`note --split` shows the result and changes nothing; with `--run` it first writes the whole old file, byte for byte, to a
new `context-before-split-<time>.md`, then a snapshot with the old headings and their last lines. It writes no decision: it
lists the lines that look like one, for the orchestrator to copy those the owner typed.

```mermaid
stateDiagram-v2
  [*] --> long: over 40 lines or 3000 characters
  long --> long: --split (shows)
  long --> archived: --split --run writes a new archive file
  long --> long: archive cannot be written, nothing changes
  archived --> short: snapshot replaced
  short --> short: --split says there is nothing to split
```

## Pitfalls
| Hazard | Where | Status |
|---|---|---|
| Hook output over about 10000 characters is kept in a file and only previewed | `scripts/fleet_journal.py` start_text | fixed: decisions come first and the rest gives way; verified on the text, the preview limit is inferred |
| A very long policy still passes that size | `scripts/fleet_journal.py` policy_block | deferred: it must never be cut; it warns |
