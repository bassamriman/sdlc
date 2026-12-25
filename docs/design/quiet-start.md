# quiet-start: design record

Text that makes an agent work worse, or do something twice, is removed.

## Slice 1: no skill sets a model or an effort

Claude Code documents that a skill's `model` and `effort` hold for the rest of the turn, and an agent's turn is its whole brief, so
a session set to high could do most of its work at low. The two frontmatter lines are deleted from every skill except orchestrate
and reflect, which lost theirs separately. `agents/reviewer.md` keeps its own.

- Nobody has observed on this machine that a skill lowers the effort when a model loads it. If it does not, the lines were dead
  text, and removing them changes nothing.
- `/sdlc:review` loses its raised setting (opus, medium): the session that spawns and merges the reviews now runs on its own model
  and effort. Reviewers and refuters keep Opus at medium effort from `agents/reviewer.md`.
- `/sdlc:par` said implementers run on Sonnet like every skill; they now run on the session's own model.
- A session keeps the model and effort that `fleet.json` or the owner gave it. The fleet's own default does not change.
- Expect more tokens per turn where the owner chose medium or high.

## Slice 2: the docs name the real models

README claimed that every skill runs on Sonnet at low effort. It now says that skills run on the session's model and effort, the
reviewer agent sets its own, and fleet sessions take `model` and `effort` from `fleet.json`, with the default that
`model_flags` in `scripts/fleet_core.py` gives (Sonnet, low). SPEC.md made no such claim.

## Slice 3: no order to read what was already shown

Unread messages reach a session without a command:

- at a prompt: `dispatch.py` runs `("nudge", nudge)` for `UserPromptSubmit`; `bus.nudge` prints each of `unread_lines()`.
- after a command: `dispatch.py` runs `("deliver", deliver)` for `PostToolUse` on `Bash`; `bus.deliver` adds them as
  `additionalContext`, except for a subagent's call (`lines = [] if event.get("agent_id") else unread_lines()`), which leaves
  them for the agent itself.

```mermaid
sequenceDiagram
  participant B as bus outbox
  participant H as hooks
  participant S as session
  S->>H: SessionStart
  H-->>S: count and send command
  B-->>H: unread messages
  H-->>S: shown at the next prompt or command (cursor advances)
```

Not covered: a standing agent. `unread_lines` returns nothing for it (`if standing(root, me): return []`), so its start line keeps
the command to read. After a failed command the messages wait for the next successful one or the next prompt. Past ten unread,
the hooks show the newest ten and name `bus.py inbox --all` for the rest.

`/sdlc:load` no longer orders `bus.py inbox`.

## Slice 4: no order to set up a folder that needs none

The orchestrator's folder is not a repository, so its start prints no `/sdlc:init` line. Every other session is unchanged,
because init is a gate for agents.

## Slice 5: how often sessions start

```mermaid
flowchart TD
  E[SessionStart event] --> P[print the start text, counting characters]
  P --> R{telemetry on?}
  R -->|no| X[exit 0]
  R -->|yes| W[append kind=start, source, chars]
  W -->|write fails| X
  W --> X
```

The row holds no path and no text. `source` is one of startup, resume, clear, compact; anything else is `unknown`, so an event
cannot put text into the log. It names no agent or fleet either, so it counts starts by source and not who restarts.

## Slice 6: other false sentences

README's `rebase` row named `--onto` and `--force-with-lease` although a pushed branch is merged, and its telemetry line now
names the start rows, as `/sdlc:telemetry` now does. The Bash guard line said `--force-with-lease` is allowed, which a fleet
session refuses. `docs/design/sessions-not-restarted.md` no longer names a project or dates.

## Pitfalls

| Hazard | Where | State |
|---|---|---|
| a standing agent told that hooks will show messages, which they never do | `scripts/session.py` | fixed, verified by test |
| a failed telemetry write costs the session start | `scripts/session.py` | fixed, verified by test |
| a failed command delivers no message until the next one | `scripts/dispatch.py` | deferred: not this branch's file, verified by reading |
