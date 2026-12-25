"""At most one live session per agent: every start asks here first, and a duplicate found later is reported."""
from __future__ import annotations

import contextlib
import subprocess
import time
from pathlib import Path

import bus
import fleet_sessions
from fleet_core import _load, _store, launched_file, load_fleet


def live_rows(listing: list[dict], root: Path, name: str) -> list[dict]:
    """The listed sessions carrying this agent's name that run a process, oldest first."""
    wanted = fleet_sessions.session_name(root, name)
    rows = [r for r in listing if r.get("name") == wanted and r.get("sessionId") and fleet_sessions.alive(r)]
    return sorted(rows, key=lambda r: r.get("startedAt", 0))


def record_started(root: Path, name: str) -> None:
    path, stamps = launched_file(root), root / bus.ORCHESTRATOR / "launched_at.json"
    path.parent.mkdir(exist_ok=True)
    _store(path, sorted(set(_load(path, [])) | {name}))
    _store(stamps, {**_load(stamps, {}), name: time.time()})


def refuse_second(root: Path, name: str) -> str | None:
    """Why no session may be started for this agent, else None. A running one is recorded as if this fleet had started it; a
    listing that could not be read starts nothing."""
    listing = fleet_sessions.listing_or_none()
    if listing is None:
        return f"{name}: the sessions could not be listed (claude agents), so nothing was started"
    if not live_rows(listing, root, name):
        return None
    kept = fleet_sessions.session_id(root, name, listing)
    record_started(root, name)
    return f"{name} already has a live session {str(kept)[:8]}; nothing was started"


def one_each(root: Path) -> None:
    """Where two live sessions carry one name: keep the recorded one, stop the others that are idle (never a busy or waiting
    one), and tell the owner once."""
    listing = fleet_sessions.listing_or_none()
    if listing is None:
        return
    for name in [*(a["name"] for a in load_fleet(root)["agents"]), bus.ORCHESTRATOR]:
        live = live_rows(listing, root, name)
        if len(live) < 2:
            continue
        kept = str(fleet_sessions.session_id(root, name, listing))
        others = [r for r in live if r["sessionId"] != kept]
        stopped = {r["sessionId"] for r in others if r.get("status") == "idle" and stop(r["sessionId"])}
        tell_duplicate(root, name, kept, others, stopped)


def stop(sid: str) -> bool:
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        return subprocess.run(["claude", "stop", sid[:8]], capture_output=True, check=False, timeout=30).returncode == 0
    return False


def reset_refusal(root: Path, name: str) -> str | None:
    """Why this agent cannot be reset now, asked before anything is stopped: the sessions cannot be listed, or a second live
    copy would be left running in the tree."""
    listing = fleet_sessions.listing_or_none()
    if listing is None:
        return f"{name}: the sessions could not be listed (claude agents)"
    kept = fleet_sessions.session_id(root, name, listing)
    others = [r["sessionId"][:8] for r in live_rows(listing, root, name) if r["sessionId"] != kept]
    return f"{name} also runs in session {', '.join(others)}: stop it first" if others else None


def tell_duplicate(root: Path, name: str, kept: str, others: list[dict], stopped: set[str]) -> None:
    from fleet_watch import log_for_owner, tell_owner  # fleet_watch imports this module

    path = root / bus.ORCHESTRATOR / "duplicates.json"
    path.parent.mkdir(exist_ok=True)
    told, ids = _load(path, {}), sorted(r["sessionId"] for r in others)
    if told.get(name) == ids:
        return
    _store(path, {**told, name: ids})
    copies = ", ".join(f"{r['sessionId'][:8]} ({'stopped' if r['sessionId'] in stopped else 'left running: ' + str(r.get('status'))})" for r in others)
    (log_for_owner if name == bus.ORCHESTRATOR else tell_owner)(root, f"{name} had more than one live session in one folder: kept {kept[:8]}, copies {copies}.")
