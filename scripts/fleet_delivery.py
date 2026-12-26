"""When a fleet may restart a session. A message is delivered to a live session by SendMessage or its own hooks; stop and
resume is for a process that is gone, or a message that sat unread while the session did nothing."""
from __future__ import annotations

import contextlib
import datetime as dt
import re
import subprocess
import time
from pathlib import Path

import bus
import fleet_sessions
import fleet_wakes
from fleet_core import _load, _store, load_fleet, repo_dir

UNREAD_RESTART_SECONDS = 120


OWNER_RESTART_SECONDS = 900  # the orchestrator's session is where the owner types: a stop throws away what they are writing


RESTART_COOLDOWN_SECONDS = 900


PROBE_LIMIT = 10  # seconds: ps and lsof


BUSY_CPU = 5.0  # percent, over all of a session's children: idle servers stay under it


def probe(command: list[str]) -> str:
    """What a command printed; empty when it cannot run or does not answer in time."""
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=PROBE_LIMIT, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def processes() -> list[tuple[int, int, float]]:
    """(pid, parent, percent of a processor) of every process."""
    found = []
    for line in probe(["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "pcpu="]).splitlines():
        with contextlib.suppress(ValueError):
            pid, parent, cpu = line.split()
            found.append((int(pid), int(parent), float(cpu.replace(",", "."))))
    return found


def children_cpu(pid: int) -> float:
    if pid <= 1:  # everything descends from the first process
        return 0.0
    table, family, total = processes(), [pid], 0.0
    for parent in family:  # grows while it is walked
        for child, its_parent, cpu in table:
            if its_parent == parent and child not in family:
                family.append(child)
                total += cpu
    return total


def clone_check_runs(root: Path, name: str) -> bool:
    """A check holds .sdlc/check/running.lock open for as long as it runs. lsof only looks: a probe lock would make a check
    that is starting wait."""
    agent = next((a for a in load_fleet(root)["agents"] if a["name"] == name), None)
    if not agent:
        return False
    lock = repo_dir(root, agent) / ".sdlc" / "check" / "running.lock"
    return lock.exists() and bool(probe(["lsof", "-t", "--", str(lock)]).strip())


def holds_slot(root: Path, name: str) -> bool:
    for slot in (root / ".sdlc" / "slots").glob("*.lock"):
        holder = _load(slot, {})
        if isinstance(holder, dict) and holder.get("agent") == name and fleet_sessions.alive(holder):
            return True
    return False


def working(root: Path, name: str, row: dict) -> str | None:
    """What shows that a silent session is waiting on its own work, else None."""
    if holds_slot(root, name) or clone_check_runs(root, name):
        return "a check runs"
    if children_cpu(int(row.get("pid") or 0)) >= BUSY_CPU:
        return "a child process uses the processor"
    return None


def in_flight(row: dict) -> bool:
    """The job record lists work of the session's own that is still to come back: stopping it would lose that."""
    folder = fleet_sessions.job_folder(row)
    try:
        flight = _load(folder / "state.json", {}).get("inFlight") if folder else None
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(flight, dict) and bool(flight.get("tasks") or flight.get("queued"))


def attached(row: dict) -> bool:
    """A `claude attach` process names the session; with no process list nobody can tell, so it counts as attached."""
    listed = probe(["ps", "-A", "-o", "command="])
    short = re.escape(str(row.get("sessionId") or "")[:8])
    return not listed or re.search(rf"claude\S*\s+attach\s+{short}", listed) is not None


def overdue(root: Path, name: str) -> str | None:
    """Why a live idle session may be restarted, else None: its oldest unread message and its job record are both older than
    the limit, and nothing shows work of its own or a person on it. No job record proves nothing, so it restarts nothing."""
    waiting = bus.waking(root, name)
    if not waiting:
        return None
    age = time.time() - dt.datetime.fromisoformat(waiting[0]["ts"]).timestamp()
    row = fleet_sessions.session_row(root, name)
    quiet = fleet_sessions.quiet_seconds(row) if row else None
    own = OWNER_RESTART_SECONDS if name == bus.ORCHESTRATOR else UNREAD_RESTART_SECONDS
    if row is None or quiet is None or min(age, quiet) <= load_fleet(root).get("unread_restart_seconds", own):
        return None
    if in_flight(row) or working(root, name, row) or attached(row):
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
