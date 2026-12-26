---
name: fleet
description: "/sdlc:fleet init <fleet.json> | status | run | launch <agent> - multi-repo epics with one isolated Claude session per agent: clones a workspace per agent, computes READY and BLOCKED waves from the dependency graph and saved contexts, launches ready agents as named background sessions. Run from the human's session; it clones repos and starts sessions."
argument-hint: "<init <fleet.json> | status | run | launch <agent>>"
disable-model-invocation: true
allowed-tools: Read, Write, Bash(python3:*), Bash(git:*), Bash(claude:*), Bash(cd:*)
---
Script: `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/fleet.py"`. Definition format and an example: `${CLAUDE_PLUGIN_ROOT}/skills/fleet/references/fleet.md`.

- **init <fleet.json>**: creates `<root>/<agent>/` with a `BRIEF.md` and a worktree of one per-fleet git store on the agent's branch, with dependencies installed once per lockfile; idempotent. The approved `fleet.json` is the go-ahead; clone without asking again. A new store must be trusted once (the human, or their auto-trust job) before a launch works.
- **status**: one line per agent from its own `.sdlc/context.md` and `state.json`. Status is read, never asked for over messages.
- **run**: `fleet.py waves`, then run `launch <agent> --run` for each READY agent; the approved split is the go-ahead, so no second confirmation. Each session is named `sdlc/<epic>/<agent>` and starts with `/sdlc:init`, then `/sdlc:load` if a saved context exists, otherwise the brief via `/sdlc:orient`. BLOCKED agents are listed with what they wait on; RUNNING ones with what they cannot land until.
- **launch <agent>**: one agent, the same way. Disk: `du` (`--json`), `cleanup --run`, `sweep` (lists only), `deps --run`.
- **plugin**: the installed plugin commit, what waits, and which code each session works with (read only).
- **standing**: `standing status | once | run | plist` for long-running agents that read reports and propose (see fleet.md).

Inside an agent session `SDLC_AGENT_WORKSPACE` is set: the hook denies edits outside the workspace and gates `SendMessage` per the epic. To talk to a peer or the orchestrator: `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/bus.py" send <agent|all|orchestrator> <text>` writes your outbox and wakes the recipient itself; the nudge hook shows yours. Message only what the graph cannot see; status is derived from saved contexts. `/sdlc:orchestrate` runs the epic from the orchestrator session (`launch orchestrator`). Re-enter a stopped agent with `claude --resume`.

Output, max 12 lines. Next: `fleet status` after agents report `pr-open`, then `/sdlc:pr address` inside each agent.
