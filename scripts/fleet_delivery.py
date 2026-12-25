"""When a fleet may restart a session. A message is delivered to a live session by SendMessage or its own hooks; stop and
resume is for a process that is gone, or a message that sat unread while the session did nothing."""
from __future__ import annotations

import datetime as dt
import time
from pathlib import Path

import bus
import fleet_sessions
import fleet_wakes
from fleet_core import _load, _store, load_fleet

UNREAD_RESTART_SECONDS = 900


RESTART_COOLDOWN_SECONDS = 900


def overdue(root: Path, name: str) -> str | None:
    """Why a live idle session may be restarted, else None: its oldest unread message and its job record are both older than
    `unread_restart_seconds`. No job record proves nothing, so it restarts nothing."""
    waiting = bus.waking(root, name)
    if not waiting:
        return None
    age = time.time() - dt.datetime.fromisoformat(waiting[0]["ts"]).timestamp()
    row = fleet_sessions.session_row(root, name)
    quiet = fleet_sessions.quiet_seconds(row) if row else None
    if quiet is None or min(age, quiet) <= load_fleet(root).get("unread_restart_seconds", UNREAD_RESTART_SECONDS):
        return None
    return f"unread {int(age)}s, idle {int(quiet)}s"


def cooling(root: Path, name: str) -> bool:
    last = _load(fleet_wakes.ledger_file(root, name), {}).get("restart")
    return bool(last) and time.time() - last["at"] < load_fleet(root).get("restart_cooldown_seconds", RESTART_COOLDOWN_SECONDS)


def started(root: Path, name: str) -> None:
    fleet_wakes.record(root, name, ["restart"], "restart")


def log(root: Path, name: str, kind: str, result: str, why: str) -> None:
    path = root / bus.ORCHESTRATOR / "restarts.log"
    path.parent.mkdir(exist_ok=True)
    with path.open("a") as handle:
        handle.write(f"{dt.datetime.now().astimezone().isoformat()} {name} {kind} {result}: {why}\n")


def ending(reasons: list) -> str:
    """A stopped session and an opened gate leave work to pick up; any other wake must not make an agent save again."""
    work = any((getattr(r, "key", None) or "").startswith(("stalled:", "gate:")) for r in reasons)
    return "Then continue your brief and /sdlc:save." if work else "Save only if your status changed."


def post(root: Path, name: str, reasons: list) -> None:
    """A live session hears a reason that is no message yet on its bus, once per key; the message then delivers it."""
    seen = _load(fleet_wakes.ledger_file(root, name), {})
    for reason in (r for r in reasons if r.key and not r.key.startswith("unread:") and f"posted:{r.key}" not in seen):
        bus.send((root, bus.ORCHESTRATOR), name, f"Fleet: {reason}. {ending([reason])}")
        fleet_wakes.record(root, name, [f"posted:{reason.key}"], "posted")


def ring_all(root: Path, me: str = bus.ORCHESTRATOR) -> list[str]:
    """One SendMessage line per live idle recipient with something unread: the caller's session delivers them."""
    names = [a["name"] for a in load_fleet(root)["agents"]] + [bus.ORCHESTRATOR]
    listing = fleet_sessions.listed_sessions()
    return [line for name in names if name != me and (line := fleet_wakes.ring(root, name, listing))]


def tell_forked(root: Path, name: str) -> None:
    from fleet_watch import log_for_owner, tell_owner  # fleet_watch imports this module

    path, sid = root / bus.ORCHESTRATOR / "forked.json", str(fleet_sessions.session_id(root, name))
    told = _load(path, {})
    if told.get(name) == sid:  # the watcher resumes again after each cooldown, and each notice wakes the orchestrator
        return
    _store(path, {**told, name: sid})
    (log_for_owner if name == bus.ORCHESTRATOR else tell_owner)(root, f"{name}: resuming forked a copy (the copy was stopped and removed), so nothing reached it. "
                     f"Look for a live process of its session in `claude agents`.")
