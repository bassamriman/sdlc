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

The status report (word, reason and PR) that equals the agent's last one is not sent: no message, no ring, no wake.
`<agent folder>/status-told` holds the last one.
