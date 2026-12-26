# Which session is calling

## One answer

`scripts/caller.py` says who runs a command, and on what evidence. The evidence is what a command cannot rewrite: its
parent processes, and the row `claude agents` gives the session they belong to. The `SDLC_*` variables never widen the
answer; one that disagrees loses, and the line says so.

```mermaid
flowchart TD
  start[fleet.py verb that changes something] --> claude{claude among the parents?}
  claude -->|no| carried{session variables?}
  carried -->|yes| unknown[unknown]
  carried -->|no| tty{terminal?}
  tty -->|yes| owner[owner]
  tty -->|no| unattended[unattended]
  claude -->|yes| row{outermost listed session above}
  row -->|none, asked twice| unknown
  row -->|folder in the fleet, name agrees, one session| mine[orchestrator, agent or standing]
  row -->|folder in the fleet, anything else| unknown
  row -->|folder elsewhere| other[outside session, or another fleet's]
```

A helper agent runs in its session's process, so it is that session. A process a session leaves behind has no claude
above it and still carries the session's variables: unknown.

## Who may do what

| Caller | May change |
|---|---|
| owner | everything |
| orchestrator | everything but `trust` |
| agent | `retire <its own name> --run` |
| outside session | `init` and `up`, while the fleet has no live orchestrator |
| unattended | `standing once` and `standing run` (below) |
| standing, another fleet's, unknown | nothing |

Changing verbs: `init`, `sync`, `resume`, `pause`, `standing once|run`, and with `--run` `relaunch`, `reset`, `rename`,
`wake`, `orchestrate`, `up`, `prune`, `retire`, `migrate`, `trust`, `launch`, `fanout`, `cleanup`, `deps`. Reads and dry
runs ask nobody, and `land` is as before.

**The exception.** A process with no claude above it, no session variables and no terminal may run `standing once` and
`standing run`, and no other verb, and only where fleet.json lists a standing agent. The reason: the launchd job that
keeps the poller running has no other proof to show. What it does is bounded by the standing agents' own budget and gates.
No variable, file or argument names a caller or switches the check off.

## Delivery and the watcher

The watcher works in its own process and passes no verb check. The two commands the plugin starts detached,
`wake --once --run` and `fanout-wake --run`, only hand over a message that is already on the bus, so anyone may run
them. A `--once` wake carries the plugin's own words, never the sender's.

## Limit

The hooks and this check are not a sandbox.

## Later

`bus.identity()` and the record of who asked and who answered still read the variables; they move to `caller.who()`.
