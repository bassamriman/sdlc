"""One step at a time, and at most one live session per agent: every start and wake takes the fleet's lock, every start asks
here first, and a duplicate found later is reported."""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import functools
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import bus
import fleet_sessions
from fleet_core import (
    _load,
    _store,
    launched_file,
    load_fleet,
    read_status,
    sessions_file,
)
from fleet_sessions import listed_sessions, session_state

STEP_WAIT = 30  # seconds a step, a start or a wake waits for another one before it gives up
LAUNCH_GRACE = 300  # seconds a started session may take to be listed
BUSY = "another step is running in this fleet"
LAUNCH_LIMIT = 120
HELD_LIMIT = 60  # seconds for one command run while the lock is held
OUTSIDE = "fleet-watch"  # the bus sender of what only the watcher saw: the orchestrator never reads its own outbox
holding: set = set()  # fleets whose lock this process holds: a step calls the functions that take it


@contextlib.contextmanager
def step(root: Path, wait: float | None = None):
    """Yields True once this process holds the fleet's step lock, False when another kept it for the whole wait. The system
    gives the lock up when its process dies, and no started session or watcher inherits it (Python opens files close-on-exec)."""
    if root in holding:
        yield True
        return
    seconds = load_fleet(root).get("step_wait_seconds", STEP_WAIT) if wait is None else wait
    (root / bus.ORCHESTRATOR).mkdir(exist_ok=True)
    with (root / bus.ORCHESTRATOR / "step.lock").open("a") as handle:
        deadline = time.monotonic() + seconds
        while not locked(handle):
            if time.monotonic() >= deadline:
                yield False
                return
            time.sleep(0.1)
        holding.add(root)
        try:
            yield True
        finally:
            holding.discard(root)


def held_step(root: Path) -> dict:
    return {"epic": load_fleet(root)["name"], "step_held": f"{BUSY}; nothing was started and nobody was woken", "launched_now": [], "woken": [],
            "messages": bus.pending(root, bus.ORCHESTRATOR), "next": "end your turn; the running step does the work"}


def start(root: Path, name: str, command: str) -> int:
    """Run a launch and return its exit code. One that timed out may have started its session: it is counted as started."""
    try:
        return subprocess.run(command, shell=True, check=False, timeout=LAUNCH_LIMIT).returncode
    except subprocess.TimeoutExpired:
        record_started(root, name)
        print(f"{name}: the launch did not answer in {LAUNCH_LIMIT} s; it may have started", file=sys.stderr)
        return 1


def bounded(command: list) -> bool:
    """A command run while the lock is held: it gets a time limit. False when it hit it and was given up."""
    try:
        subprocess.run(command, capture_output=True, check=False, timeout=HELD_LIMIT)
    except subprocess.TimeoutExpired:
        return False
    return True


def alone(refused: str):
    """For a fleet.py verb that stops a session and starts it later: with --run, the lock is held from before the first stop
    to the last start, and a held lock refuses with nothing changed."""
    def wrap(verb):
        @functools.wraps(verb)
        def run(root: Path, args: list[str]) -> int:
            if "--run" not in args:
                return verb(root, args)
            with step(root) as mine:
                if mine:
                    return verb(root, args)
            print(f"{BUSY}; {refused}")
            return 5
        return run
    return wrap


def locked(handle) -> bool:
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def live_rows(listing: list[dict], root: Path, name: str) -> list[dict]:
    """The listed sessions carrying this agent's name that run a process, oldest first."""
    wanted = fleet_sessions.session_name(root, name)
    rows = [r for r in listing if r.get("name") == wanted and r.get("sessionId") and fleet_sessions.alive(r)]
    return sorted(rows, key=lambda r: r.get("startedAt", 0))


def record_started(root: Path, name: str) -> None:
    """A session was just started. The id of the one it replaces is forgotten, so no wake resumes that one meanwhile."""
    record_running(root, name)
    stamp(root, name, time.time())
    ids = _load(sessions_file(root), {})
    if ids.pop(name, None):
        _store(sessions_file(root), ids)


def just_started(root: Path, name: str, listing: list[dict]) -> bool:
    """Started by this fleet a moment ago and not in the list yet: it counts as live, for a bounded time."""
    at = _load(root / bus.ORCHESTRATOR / "launched_at.json", {}).get(name, 0)
    wanted = fleet_sessions.session_name(root, name)
    since = (at - LAUNCH_LIMIT - 30) * 1000  # rows of sessions long ended stay listed; a row's start is in milliseconds
    return (time.time() - at < LAUNCH_GRACE and name in _load(launched_file(root), [])  # reset takes it off that list
            and not any(r.get("name") == wanted and (r.get("startedAt") or 0) >= since for r in listing))


def unlisted(root: Path, name: str) -> bool:
    """Just started and not listed yet: nothing may resume an earlier session of this agent meanwhile."""
    stamped = _load(root / bus.ORCHESTRATOR / "launched_at.json", {}).get(name, 0)
    return time.time() - stamped < LAUNCH_GRACE and just_started(root, name, listed_sessions())


def record_running(root: Path, name: str) -> None:
    path = launched_file(root)
    path.parent.mkdir(exist_ok=True)
    _store(path, sorted(set(_load(path, [])) | {name}))


def stamp(root: Path, name: str, at: float) -> None:
    """When the agent's session was started; 0 for one known to have been listed, which no wait is owed."""
    stamps = root / bus.ORCHESTRATOR / "launched_at.json"
    stamps.parent.mkdir(exist_ok=True)
    _store(stamps, {**_load(stamps, {}), name: at})


def refuse_second(root: Path, name: str) -> str | None:
    """Why no session may be started for this agent, else None. A running one is recorded as if this fleet had started it; a
    listing that could not be read starts nothing."""
    listing = fleet_sessions.listing_or_none()
    if listing is None:
        return f"{name}: the sessions could not be listed (claude agents), so nothing was started"
    if not live_rows(listing, root, name):
        return f"{name} was just started and may not be listed yet; nothing was started" if just_started(root, name, listing) else None
    kept = fleet_sessions.session_id(root, name, listing)
    record_running(root, name)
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
    path = root / bus.ORCHESTRATOR / "duplicates.json"
    path.parent.mkdir(exist_ok=True)
    told, ids = _load(path, {}), sorted(r["sessionId"] for r in others)
    if told.get(name) == ids:
        return
    _store(path, {**told, name: ids})
    copies = ", ".join(f"{r['sessionId'][:8]} ({'stopped' if r['sessionId'] in stopped else 'left running: ' + str(r.get('status'))})" for r in others)
    (log_for_owner if name == bus.ORCHESTRATOR else tell_owner)(root, f"{name} had more than one live session in one folder: kept {kept[:8]}, copies {copies}.")


def recently_launched(root: Path, name: str) -> bool:
    """A background session is not listed for a moment after `claude --bg` returns, so it must not read as lost yet."""
    at = _load(root / bus.ORCHESTRATOR / "launched_at.json", {}).get(name, 0)
    return time.time() - at < LAUNCH_GRACE


def is_lost(root: Path, agent: dict) -> bool:
    """Recorded as launched, yet no session exists and nothing was saved. Never judged when the session list is empty: a failed
    `claude agents` listing looks the same, and a second session in the same clone is worse than a late relaunch."""
    return (not recently_launched(root, agent["name"]) and bool(listed_sessions()) and session_state(root, agent["name"]) == "absent"
            and read_status(root, agent)["status"] in ("not-started", "no-workspace"))


def turn(root: Path, run: bool):
    """The step lock for what acts; a dry run decides nothing and needs none."""
    return step(root) if run else contextlib.nullcontext(True)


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
