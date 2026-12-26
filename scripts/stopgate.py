#!/usr/bin/env python3
"""Stop hook for fleet sessions. A turn never ends on unread bus messages: they are shown as the reason to continue (reading
them marks them read, so this cannot loop). Then agents keep going while the plan has work left: a turn may end when the
saved status is not in-progress (waiting, blocked, pr-open, done), or when no commit landed since the last nudge (stuck). The plan
rule does not apply to the orchestrator or a paused agent. Inert outside a fleet."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import bus
import fleet
import fleet_state
import hooktime

NUDGE = ("sdlc fleet: your plan still has work and **Status** is in-progress. Continue with the next slice now "
         "(/sdlc:red); when every slice is committed run /sdlc:wrap then /sdlc:pr open; if you cannot continue, "
         "save **Status**: waiting:<who> or blocked with the reason and stop.")


def clone(workspace: Path) -> Path:
    """The agent's clone: the workspace when it is a repository, else its one child that is."""
    if (workspace / ".git").exists():
        return workspace
    return next((p for p in sorted(workspace.iterdir()) if (p / ".git").exists()), workspace)


def head(repo: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()


def should_continue(repo: Path) -> bool:
    """In progress, with a plan, and a commit landed since the last nudge (or no nudge yet)."""
    if not (repo / ".sdlc" / "plan.md").exists() or not fleet_state.saved_status(repo).startswith("in-progress"):
        return False
    marker = repo / ".sdlc" / "nudged-at"
    now = head(repo)
    if marker.exists() and marker.read_text().strip() == now:
        return False  # nudged before and nothing was committed since: stuck, let the turn end
    marker.write_text(now)
    return True


def paused() -> bool:
    root = os.environ.get("SDLC_FLEET_ROOT")
    return bool(root) and os.environ.get("SDLC_AGENT_NAME") in fleet.held(Path(root))


def outside_the_plan() -> bool:
    """The orchestrator, a paused agent and a standing agent have no plan to be nudged along."""
    name, root = os.environ.get("SDLC_AGENT_NAME"), os.environ.get("SDLC_FLEET_ROOT")
    return name == "orchestrator" or paused() or bool(root and name and bus.standing(Path(root), name))


def block(reason: str) -> int:
    print(json.dumps({"decision": "block", "reason": reason}))
    return 0


def main(seen: dict) -> int:
    if not sys.stdin.isatty():
        event = json.load(sys.stdin)
        seen["sid"] = event.get("session_id") if isinstance(event, dict) else None
    unread = bus.unread_lines()
    if unread:
        return block("\n".join(["sdlc fleet: unread messages; act on them before you end your turn."] + unread))
    workspace = os.environ.get("SDLC_AGENT_WORKSPACE")
    if not workspace or outside_the_plan():
        return 0
    if should_continue(clone(Path(workspace))):
        return block(NUDGE)
    return 0


if __name__ == "__main__":
    began, seen, code = time.perf_counter(), {}, 0
    try:
        code = main(seen)
    except Exception:  # a broken stop hook must never trap a session
        code = 0
    hooktime.write_row("Stop", "", seen.get("sid"), (time.perf_counter() - began) * 1000, {})
    sys.exit(code)
