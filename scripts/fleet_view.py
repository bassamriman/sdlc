"""Fleet view: the status report, the agents table and opening an agent's clone in the IDE."""
from __future__ import annotations

import bus
import json
import shlex
import subprocess
import sys
import time
from pathlib import Path

from fleet_core import _load, held, load_fleet, read_status, repo_dir, retired, sessions_file
from fleet_sessions import listed_sessions, row_of, session_id, session_state
from fleet_waves import watcher_alive


def snapshot(root: Path) -> str:
    """Comparable view of what the orchestrator waits on: every agent status plus the count of messages."""
    return json.dumps({"status": [read_status(root, a)["status"] for a in load_fleet(root)["agents"]], "messages": len(bus.all_messages(root))})


def wait_for_change(root: Path, seconds: float) -> bool:
    before, deadline = snapshot(root), time.time() + seconds
    while time.time() < deadline:
        time.sleep(5)
        if snapshot(root) != before:
            return True
    return False


def status_report(root: Path) -> dict:
    fleet = load_fleet(root)
    titles = {r.get("sessionId"): r.get("name") for r in listed_sessions()}
    ids = _load(sessions_file(root), {})
    return {"epic": fleet["name"], "watcher": "alive" if watcher_alive(root) else "dead", "agents": [{**read_status(root, a), "held": a["name"] in held(root), "retired": a["name"] in retired(root), **session_label(a["name"], ids.get(a["name"]), titles)} for a in fleet["agents"]]}


def session_label(agent: str, sid: str | None, titles: dict) -> dict:
    """The agent's real session found by id, with whatever title it shows now (a session can lose its fleet name) and the agent it belongs to."""
    return {"session": {"id": sid[:8], "title": titles.get(sid), "agent": agent}} if sid else {}


def agent_row(root: Path, name: str, status: dict, listing: list[dict]) -> list[str]:
    """One table line: the session is found by its recorded id, so a retitled one still reads as its agent."""
    row = row_of(listing, session_id(root, name, listing))
    label = status.get("status", "-") + (" (paused)" if name in held(root) else "") + (" (retired)" if name in retired(root) else "")
    state = session_state(root, name, listing)
    shown = "resting" if state == "stopped" else state  # no process (Claude Code retires idle ones): the next wake resumes it
    return [name, label, shown, ((row or {}).get("name") or "-")[:60], status.get("pr") or "-"]


def agents_table(root: Path) -> str:
    listing = listed_sessions()
    rows = [["AGENT", "STATUS", "SESSION", "TITLE", "PR"]]
    rows += [agent_row(root, a["name"], read_status(root, a), listing) for a in load_fleet(root)["agents"]]
    rows.append(agent_row(root, bus.ORCHESTRATOR, {}, listing))
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(cell.ljust(w) for cell, w in zip(r, widths)).rstrip() for r in rows)


def view(root: Path, *, run: bool) -> int:
    """The fleet's table, then the agent view filtered to its sessions (whose titles may not name them): prints the command, or opens it with --run."""
    print(agents_table(root), flush=True)
    command = ["claude", "agents", "--cwd", str(root)]
    if not run:
        print(" ".join(shlex.quote(c) for c in command))
        return 0
    return subprocess.call(command)


def ide(root: Path, args: list[str]) -> int:
    """Open an agent's own clone (or a file in it) in the IDE: `ide <agent|orchestrator> [file[:line]] [--print]`."""
    fleet = _load(root / ".sdlc" / "fleet.json", {"agents": []})
    name = args[0] if args else ""
    agent = next((a for a in fleet["agents"] if a["name"] == name), None)
    place = repo_dir(root, agent) if agent else root / bus.ORCHESTRATOR if name == bus.ORCHESTRATOR else None
    if place is None:
        print(f"unknown agent {name!r}; one of {[a['name'] for a in fleet['agents']] + [bus.ORCHESTRATOR]}")
        return 2
    rest = [a for a in args[1:] if a != "--print"]
    target = str(place / rest[0]) if rest else str(place)
    return subprocess.call([sys.executable, str(Path(__file__).with_name("ide.py")), target] + [a for a in args[1:] if a == "--print"])
