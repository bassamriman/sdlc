---
name: sessions
description: Show the agent view filtered to this fleet's sessions, open an agent's clone in the IDE, or retire a finished agent - lists the sessions by agent with their status, state and PR, and prints the agent view command. Use when asked to see, watch, list, open or clean up the fleet's agents or sessions.
argument-hint: "[fleet root] [ide <agent> [file[:line]] | retire <agent> [--delete-clone] | reset <agent>]"
allowed-tools: Bash(python3:*), Bash(claude agents:*)
model: sonnet
effort: low
---
1. Root: `$ARGUMENTS`, else `$SDLC_FLEET_ROOT`, else the current fleet (`.sdlc/fleet.json` above the cwd).
2. List the sessions first, from the root: `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/fleet.py" agents` and show its table (agent, status, session state, current title, PR). It finds each session by its recorded id, so one the model retitled still reads as its agent. Flag any `blocked` or `absent` one still in progress (`resting` is normal: the next wake resumes it) and say what to run (`fleet.py wake <agent> --run`, or `/sdlc:orchestrate`). A title that is not `sdlc/<epic>/<agent>`: offer `fleet.py rename <agent> --run` once it is idle (it restarts the session and clears its job temp folder).
3. Then print the command for the user to run in their own terminal (the interactive view needs a terminal): `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/fleet.py" view --run` from the root; it prints the same table and opens `claude agents --cwd <root>`.
4. `ide <agent> [file[:line]]`: open that agent's own clone (or a file in it) in the IDE: `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/fleet.py" ide <agent> [file[:line]]` from the root; `orchestrator` opens the orchestrator's folder.
5. `retire <agent> [--delete-clone]`: run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/fleet.py" retire <agent> --run` from the root and report what it stopped; no chat confirmation, since it refuses anything that would lose work. It stops the session, which stays listed, and keeps the clone unless `--delete-clone`, which refuses while anything is unpushed; unread messages, a busy session or no saved `done` refuse it, and `--force` is for the human to ask.
6. `reset <agent>`: run `fleet.py reset <agent> --run` and report; no chat confirmation, since nothing is lost: work kept on a local `backup/<agent>-<time>` branch, clone back on a fresh branch from the base, state cleared, agent relaunched with its brief.
