# Answers: nobody waits for a person who is away

## Waiting and blocked

`waiting` means that somebody else acts next and names who: `waiting:owner`, `waiting:orchestrator`, `waiting:<agent>`.
`blocked` means that the agent cannot go on and nobody has been asked. `blocked:<gate>` keeps its form and meaning.
`waiting` that names nobody, such as "waiting for a reply", is free text and reads as unknown, as before; `state.py status`
refuses it, and refuses a name the fleet does not have or the agent's own.

| word | who acts next | does the session go on | the owner sees | readers |
|---|---|---|---|---|
| not-started | the fleet | it is launched | Who does what | unchanged |
| in-progress | the agent | yes (stop hook, stall wake) | Who does what | unchanged |
| waiting:`<who>` | the one named | it ends its turn; a message, an answer or landed merge dependencies wake it | `owner`: a line in Waits on you; else Who does what | fleet_core: at work, never done, its own merged PR still makes it done. fleet_waves: merge dependencies wake it unless it waits on the owner. fleet_status: word and reason. fleet_status_waits: the owner line. notify: told once. mission: `waiting:owner` counts as a blocked spell |
| blocked | nobody has been asked | no | Who does what, with the reason | unchanged |
| blocked:`<gate>` | the owner | no; woken when the gate is auto | Waits on you | unchanged |
| pr-open, done | as before | | | unchanged |

An older copy of the plugin reads `waiting:<who>` as an unknown word: an agent at work, never done, no dependency
satisfied, not woken for stopping. Its `state.py status` refuses the word. No saved context.md changes meaning.

`state.py status waiting:<who> --reason "<text>"` keeps the reason on the status line.

## A repeated report

The status report (word, reason, PR and the clone's HEAD commit) that equals the agent's last one, from the same
session, is not sent: no message, no ring, no wake. A new commit is news: a reworked PR saved `pr-open` again is how
the orchestrator learns that it is ready. `<agent folder>/status-told` holds the last one.

## The list of questions

`<fleet root>/orchestrator/decisions.json`, written only by `fleet.py ask` and `fleet.py answer`, under one lock
(`decisions.lock`) and swapped in whole; `decisions.tell.lock` lets one program at a time send answers. A file that does not read is reported and left as it is. To protect from
writes by hand: `*/orchestrator/decisions.json` and `decisions.lock` (not yet done; a guard change).

```json
{"next": 4, "questions": [
  {"n": 1, "by": "api", "at": "<time>", "question": "Keep the old column?", "options": {"a": "keep", "b": "drop"},
   "recommended": "a", "meanwhile": "I build the next slice", "unanswered": "the column stays",
   "answer": {"letter": "b", "by": "terminal", "at": "<time>"}},
  {"n": 2, "by": "orchestrator", "at": "<time>", "question": "Release today?", "options": {"a": "yes", "b": "no"},
   "recommended": "b", "meanwhile": "work goes on", "unanswered": "no release", "answer": null},
  {"n": 3, "by": "web", "at": "<time>", "question": "Which name?", "options": {"a": "one", "b": "two"},
   "recommended": "a", "meanwhile": "I use one", "unanswered": "one stays",
   "answer": {"letter": "a", "by": "orchestrator", "at": "<time>", "said": "3 a"}}
]}
```

```mermaid
sequenceDiagram
    participant A as agent
    participant R as decisions.json
    participant P as status page
    participant O as owner
    A->>R: fleet.py ask (lock, next number)
    R->>P: open question
    O->>R: fleet.py answer "1 b" (all parts or none)
    R-->>O: refused and unchanged: unknown number or letter, answered already, agent session, damaged file
    R->>A: bus message and wake
    R->>P: question leaves, answer shows for 24 hours
```

- Numbers are never given twice: `next` outlives the questions, which leave 30 days after their answer, and is also held
  in `decisions.lock`, so a record that is moved away gives no number again.
- An asker has at most five open questions. An answer not yet sent to its asker is marked and goes with the next
  ask or answer.
- "A terminal" means a keyboard, no session and no sign of an agent; anything else needs `--said`.
- `--reason` is one quoted text, and is refused beside `blocked:<gate>`, whose form carries nothing after it.
- An answer in a session needs `--said`, the owner's own words; it is kept and shown, so the owner can object. An agent
  session answers nothing. An answer opens no gate, grants no trust and allows no refused command.
- `waiting:owner` with no open question shows on the page as such, with its reason.

| Pitfall | where | state |
|---|---|---|
| Two writers give one number | decisions.locked | fixed: one lock over read and write, verified by a test |
| Text of a session reaches the owner's page | decisions.shown | fixed: markup and links removed, lengths bounded |
| A write by hand forges a question or an answer | decisions.record_file | deferred: the guard is another agent's file |
| The orchestrator words `--said` itself | decisions.answer | deferred: not provable; the page shows how each answer came |

## No orders to wait

The fleet's way, said in the start text and in each skill that would ask a person: ask through the list, take the
recommended answer when it can be undone, go on with other work, and save `waiting:<who>` only when nothing else is
left. What cannot be undone is never done on an assumption. Outside a fleet the skills ask as before.

| words | before | after |
|---|---|---|
| nine skills touched | 3461 | 3418 |
| agent start text | 340 | 320 |
| orchestrator start text | 59 | 56 |

## After a compaction

Before: `session.py` (source `compact`) said the gates and the saved Status, Branch and Next; `precompact.py` asked the
summary to keep slices and decisions, and only with a stack pack. Missing were the brief's path and the open questions.
`precompact.py` now puts them, the next step as it was saved, with the gates and the next step, into the compaction instructions of every fleet session,
the orchestrator's too. A damaged record is said and the compaction goes on. This relies on the summary keeping what
the instructions ask; `session.py` is not changed.
