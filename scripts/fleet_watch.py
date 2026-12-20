"""Fleet watcher: the loop that turns merges and messages into wakes, and alarms on stalled agents."""
from __future__ import annotations

import bus
import datetime as dt
import json
import shutil
import subprocess
import time
import traceback
import fleet_wakes
from pathlib import Path

from fleet_core import _load, _store, active, load_fleet, read_status, waves
from fleet_disk import warning
from fleet_sessions import RECOVERABLE, listed_sessions, quiet_seconds, session_name, session_state, wake_now
from fleet_waves import base_sha, orchestrate, wake_waiting


WATCH_INTERVAL = 60


STALL_SECONDS = 600


def tell_owner(root: Path, text: str) -> None:
    """Reach the human: a desktop notification where there is one, always the log and the orchestrator's inbox."""
    log = root / bus.ORCHESTRATOR / "stalls.log"
    log.parent.mkdir(exist_ok=True)
    with log.open("a") as f:
        f.write(f"{dt.datetime.now(dt.timezone.utc).isoformat()} {text}\n")
    bus.send((root, bus.ORCHESTRATOR), bus.ORCHESTRATOR, text)
    if shutil.which("osascript"):
        script = f"display notification {json.dumps(text)} with title \"sdlc fleet: blocked on you\""
        try:
            subprocess.run(["osascript", "-e", script], capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass  # the log and the inbox already carry it


def stall_alarms(root: Path, listing: list[dict]) -> list[str]:
    """Tell the owner once about each agent that has waited on a human (permission, trust, a question) for over STALL_SECONDS."""
    if not listing:  # claude could not be listed: tell nobody and forget nothing
        return []
    path = root / bus.ORCHESTRATOR / "stalls.json"
    told = _load(path, {})
    sent = []
    for name in [*active(root), bus.ORCHESTRATOR]:
        row = next((r for r in listing if r.get("name") == session_name(root, name)), None)
        quiet = quiet_seconds(row) if row and row.get("status") == "waiting" else None
        key = f"{row.get('sessionId')}:{row.get('waitingFor')}" if row else ""
        if quiet is None or quiet < STALL_SECONDS or told.get(name) == key:
            continue
        told[name] = key
        tell_owner(root, f"{name} has waited {int(quiet // 60)} min on you ({row.get('waitingFor') or 'input'}): open session {row['name']} ({str(row.get('sessionId'))[:8]}) with `claude attach {str(row.get('sessionId'))[:8]}` or in claude agents.")
        sent.append(name)
    _store(path, {n: k for n, k in told.items() if n in sent or any(k == f"{r.get('sessionId')}:{r.get('waitingFor')}" for r in listing)})
    return sent


def watch_signature(root: Path) -> str:
    """What changes when something happens outside any session: the base tip (a PR merged on GitHub), each status, and the
    orchestrator's unread count (a message sent while it was busy, whose wake had no effect, is retried once it is idle)."""
    statuses = ",".join(f"{a['name']}={read_status(root, a)['status']}" for a in load_fleet(root)["agents"])
    return f"{base_sha(root, load_fleet(root))}|{statuses}|unread={bus.unread_count(root, bus.ORCHESTRATOR)}"


def watch_step(root: Path) -> dict:
    """One orchestrate step; a failing one is logged, and the orchestrator is still woken to look."""
    try:
        return orchestrate(root, run=True)
    except Exception:
        log_watch_error(root)
        return {}


def retry_owed(root: Path) -> None:
    """A wake that found its agent busy, or a SendMessage nobody sent, is owed until the ledger says it landed."""
    try:
        wake_waiting(root, waves(root), run=True)
    except Exception:
        log_watch_error(root)


def watch_tick(root: Path, last: str | None, owed: bool) -> tuple[str, bool, bool]:
    """One poll: (signature, a wake is still owed, the epic is done). With no earlier signature there is nothing to compare."""
    now = watch_signature(root)
    stall_alarms(root, listed_sessions())
    if tight := warning(root):
        tell_owner(root, tight)
    last = last or now
    unread = bus.unread_count(root, bus.ORCHESTRATOR)
    retry_owed(root)
    changed = now != last and (unread or now.rsplit("|", 1)[0] != last.rsplit("|", 1)[0])  # reading the messages alone wakes nobody
    if changed or owed or (unread and session_state(root, bus.ORCHESTRATOR) in RECOVERABLE):
        step = watch_step(root) if now != last else {}
        key = fleet_wakes.unread_key(root, bus.ORCHESTRATOR)
        woke = wake_now(root, bus.ORCHESTRATOR, "Fleet: something changed outside the sessions (a merge, a status or a message); run fleet.py orchestrate --run.", [key] if key else [])
        if step.get("epic_done"):
            return now, False, True
        owed = not woke and unread > 0  # a wake that had no effect (busy) is retried until read
    return now, owed, False


def log_watch_error(root: Path) -> None:
    log = root / bus.ORCHESTRATOR / "watch.log"
    log.parent.mkdir(exist_ok=True)
    with log.open("a") as f:
        f.write(f"{dt.datetime.now(dt.timezone.utc).isoformat()} {traceback.format_exc()}")


def watch(root: Path) -> int:
    """Background poller started by `up` and `orchestrate`: when a merge or status change happens that no hook saw (a PR merged on
    GitHub), run one orchestrate step, which wakes whoever is waiting, and wake the orchestrator. A failed poll is logged to
    orchestrator/watch.log and retried; exits when the epic is done or the fleet is gone."""
    try:
        last = watch_signature(root)
    except Exception:  # the watcher must outlive any one bad read
        log_watch_error(root)
        last = None
    owed = False
    while True:
        time.sleep(WATCH_INTERVAL)
        if not (root / ".sdlc" / "fleet.json").exists():
            return 0
        try:
            last, owed, done = watch_tick(root, last, owed)
        except Exception:
            log_watch_error(root)
            continue
        if done:
            return 0
