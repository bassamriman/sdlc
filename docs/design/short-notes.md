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
