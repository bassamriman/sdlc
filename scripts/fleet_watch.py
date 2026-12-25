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
from fleet_sessions import STUCK_SECONDS, WAKEABLE, listed_sessions, quiet_seconds, session_name, session_state, wake_now
from fleet_waves import base_sha, orchestrate, wake_waiting


WATCH_INTERVAL = 60


STALL_SECONDS = 600


STUCK_NOTICE_SECONDS = 3600  # a slow check under load goes silent again and again


OUTSIDE = "fleet-watch"  # the bus sender of what only the watcher saw: the orchestrator never reads its own outbox


def tell_owner(root: Path, text: str) -> None:
    """Reach the human and the orchestrator: log_for_owner, and the orchestrator's inbox. For a notice about the
    orchestrator's own session use log_for_owner alone: on its bus it would wake the very session that waits."""
    log_for_owner(root, text)
    bus.send((root, OUTSIDE), bus.ORCHESTRATOR, text)  # not as the orchestrator: a reader never sees its own messages


def log_for_owner(root: Path, text: str) -> None:
    """The log, and a desktop notification where there is one."""
    log = root / bus.ORCHESTRATOR / "stalls.log"
    log.parent.mkdir(exist_ok=True)
    with log.open("a") as f:
        f.write(f"{dt.datetime.now(dt.timezone.utc).isoformat()} {text}\n")
    if shutil.which("osascript"):
        script = f"display notification {json.dumps(text)} with title \"sdlc fleet: blocked on you\""
        try:
            subprocess.run(["osascript", "-e", script], capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass  # the log already carries it


def stall(root: Path, name: str, row: dict) -> tuple[str, str] | None:
    """(what identifies this stall, what to tell) for a session waiting on a human, or busy with no output past `stuck_seconds`."""
    quiet = quiet_seconds(row)
    if quiet is None:
        return None
    sid = str(row.get("sessionId"))
    opened = f"session {row['name']} ({sid[:8]}) with `claude attach {sid[:8]}` or in claude agents"
    if row.get("status") == "waiting" and quiet >= STALL_SECONDS:
        return (f"{row.get('sessionId')}:{row.get('waitingFor')}",
                f"{name} has waited {int(quiet // 60)} min on you ({row.get('waitingFor') or 'input'}): open {opened}.")
    if row.get("status") == "busy" and quiet > load_fleet(root).get("stuck_seconds", STUCK_SECONDS):
        silent = (f"{name} is busy with no output for {int(quiet / 60)} min and is not stopped for you: look at {opened}; "
                  f"`fleet.py wake {name} --force-restart --run` restarts it, which is the owner's call: a long check is silent too.")
        return f"stuck:{row.get('sessionId')}", silent
    return None


def stall_alarms(root: Path, listing: list[dict]) -> list[str]:
    """Tell the owner once about each agent that waits on a human, or has gone silent while busy."""
    if not listing:  # claude could not be listed: tell nobody and forget nothing
        return []
    path = root / bus.ORCHESTRATOR / "stalls.json"
    told = _load(path, {})
    sent, current = [], {}
    stamps_file = root / bus.ORCHESTRATOR / "stuck_told.json"
    stamps = _load(stamps_file, {})
    for name in [*active(root), bus.ORCHESTRATOR]:
        row = next((r for r in listing if r.get("name") == session_name(root, name)), None)
        found = stall(root, name, row) if row else None
        if not found:
            continue
        key, text = found
        current[name] = key
        if told.get(name) != key and time.time() - stamps.get(key, 0) < STUCK_NOTICE_SECONDS:
            current.pop(name)  # held back, not told: it is due again once the hour has passed
            continue
        if told.get(name) != key:
            if key.startswith("stuck:"):
                stamps[key] = time.time()
            (log_for_owner if name == bus.ORCHESTRATOR else tell_owner)(root, text)
            sent.append(name)
    _store(path, current)
    _store(stamps_file, stamps)
    return sent


def watch_signature(root: Path) -> str:
    """What changes when something happens outside any session: the base tip (a PR merged on GitHub), each status, and the
    orchestrator's unread count (a message sent while it was busy, whose wake had no effect, is retried once it is idle)."""
    statuses = ",".join(f"{a['name']}={read_status(root, a)['status']}" for a in load_fleet(root)["agents"])
    return f"{base_sha(root, load_fleet(root))}|{statuses}|unread={bus.unread_count(root, bus.ORCHESTRATOR)}"


def watch_step(root: Path) -> dict:
    """One orchestrate step; a failing one is logged, and the orchestrator is still woken to look."""
    try:
        return orchestrate(root, run=True, read=False)  # no session sees this step's output, so nothing is marked read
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
    if last and now.startswith("None|"):  # no answer from the origin is not a base move
        now = f"{last.split('|', 1)[0]}|{now.split('|', 1)[1]}"
    stall_alarms(root, listed_sessions())
    if tight := warning(root):
        tell_owner(root, tight)
    last = last or now
    unread = bus.unread_count(root, bus.ORCHESTRATOR)
    retry_owed(root)
    changed = now != last and (unread or now.rsplit("|", 1)[0] != last.rsplit("|", 1)[0])  # reading the messages alone wakes nobody
    if changed or owed or (unread and session_state(root, bus.ORCHESTRATOR) in WAKEABLE):
        step = watch_step(root) if now != last else {}
        if now.rsplit("|", 1)[0] != last.rsplit("|", 1)[0] and not bus.waking(root, bus.ORCHESTRATOR):  # a merge no message tells of
            bus.send((root, OUTSIDE), bus.ORCHESTRATOR, "Fleet: a merge or a status changed outside the sessions; run fleet.py orchestrate --run.")
            unread = bus.unread_count(root, bus.ORCHESTRATOR)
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
