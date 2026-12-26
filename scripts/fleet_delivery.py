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
import events
import fleet_sessions
import fleet_wakes
from fleet_core import _load, _store, active, load_fleet, parked, read_status, repo_dir
from fleet_single import OUTSIDE, log_for_owner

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


TRIAL_SECONDS = 120  # a trial that has not failed again by then works


QUIET_FLEET_SECONDS = 900


ADVICE = {"rate_limit": ("a usage limit", "wait for the reset, or raise the limit"),
          "authentication_failed": ("an expired or invalid login", "run `claude` and /login"),
          "oauth_org_not_allowed": ("a login the organisation refuses", "run `claude` and /login with an allowed account"),
          "cloud_credential_error": ("cloud credentials that do not load", "refresh them")}


def quiet_at(root: Path, name: str, listing: list[dict]) -> tuple[dict | None, float | None]:
    """The session's row, and when its job record last changed."""
    row = next((r for r in listing if r.get("name") == fleet_sessions.session_name(root, name)), None)
    quiet = fleet_sessions.quiet_seconds(row) if row else None
    return row, None if quiet is None else time.time() - quiet


def recovered(root: Path, pause: dict, listing: list[dict]) -> bool:
    """A session works again: the trial has lasted without failing, or one that died is busy well after its failure."""
    trial = pause.get("trial")
    if trial and time.time() - trial["at"] >= TRIAL_SECONDS and all(died < trial["at"] for died in pause["died"].values()):
        wrote = quiet_at(root, trial["name"], listing)[1]
        if wrote is not None and wrote >= trial["at"]:
            return True
    for name, died in pause["died"].items():
        row, wrote = quiet_at(root, name, listing)
        if row and row.get("status") == "busy" and wrote is not None and wrote > died + TRIAL_SECONDS:
            return True
    return False


def try_one(root: Path, name: str) -> bool:
    """Resume one session to see whether the account works; a live one only when stopping it loses nothing."""
    with fleet_wakes.lock(root, name) as mine:
        state = fleet_sessions.session_state(root, name) if mine else None
        if state not in ("idle", "stopped"):
            return False
        if state == "idle":
            row = fleet_sessions.session_row(root, name)
            quiet = fleet_sessions.quiet_seconds(row) if row else None
            if row is None or quiet is None or (name == bus.ORCHESTRATOR and quiet <= OWNER_RESTART_SECONDS):
                return False
            if in_flight(row) or working(root, name, row) or attached(row):
                return False
        command = fleet_sessions.wake_command(root, name, "Fleet: the account failed earlier. Continue where you were.")
        if not command:
            return False
        stopped = fleet_sessions.stop_and_wait(root, name) if state == "idle" else fleet_sessions.confirm_gone(root, name)
        if not stopped:
            return False
        result = fleet_sessions.resume_with(command)
        log(root, name, "trial", result, "the account failed earlier")
        return result == "sent"


def account_tick(root: Path, listing: list[dict]) -> None:
    """While the account fails: tell the owner once, try one session when due, and lift the pause when one works."""
    pause = events.paused(root)
    if not pause or not listing:
        return
    now = time.time()
    if recovered(root, pause, listing):
        for name in pause["died"]:
            fleet_wakes.forget(root, name)  # its wakes never reached a turn: they are owed again
        with events.pause_edit(root) as state:
            state.update(died={}, recovered=now, trial=None)
        return
    if not pause.get("told"):
        what, do = ADVICE.get(pause["error"], ("a problem with the account", "check the account"))
        since = dt.datetime.fromtimestamp(pause["since"]).strftime("%H:%M")
        log_for_owner(root, f"The fleet is paused since {since}: {what} ({pause['error']}). Nothing is woken. You can {do}; "
                            f"one session tries again by itself, and the fleet goes on when it works.")
        with events.pause_edit(root) as state:
            state["told"] = True
    trial = pause.get("trial")
    if now < pause["next"] or (trial and now - trial["at"] < TRIAL_SECONDS) or fleet_wakes.gated(root, "wake"):
        return
    # an agent before the orchestrator: the owner types there
    names = sorted({*pause["died"], *active(root)}, key=lambda n: (n == bus.ORCHESTRATOR, n not in pause["died"], n))
    tried = next((n for n in names if n not in parked(root) and try_one(root, n)), None)
    with events.pause_edit(root) as state:
        state.update(next=now + events.TRY_EVERY, trial={"name": tried, "at": now} if tried else None)


def last_activity(root: Path, names: list[str], listing: list[dict]) -> float | None:
    """The newest turn, check, commit or message; None when there is no sign of any of them."""
    times = []
    for name in [*names, bus.ORCHESTRATOR]:
        row, wrote = quiet_at(root, name, listing)
        if row and row.get("status") == "busy" and working(root, name, row):
            times.append(time.time())
        times.append(wrote)
    files = [p for p in root.glob("*/outbox.jsonl") if p.parent.name != OUTSIDE] + list((root / ".sdlc" / "slots").glob("*.lock"))
    for agent in load_fleet(root)["agents"]:
        repo = repo_dir(root, agent)
        files += list((repo / ".sdlc" / "check").glob("*"))
        committed = probe(["git", "-C", str(repo), "log", "-1", "--format=%ct"]).strip() if repo.exists() else ""
        times.append(float(committed) if committed.isdigit() else None)
    for path in files:
        with contextlib.suppress(OSError):
            times.append(path.stat().st_mtime)
    return max((t for t in times if t is not None), default=None)


def why_quiet(root: Path, names: list[str]) -> str:
    agents = [a for a in load_fleet(root)["agents"] if a["name"] in names]
    said = [f"{a['name']} is {read_status(root, a)['status']}" for a in agents]
    if fleet_wakes.held_back(root).get("wake"):
        said.insert(0, "the wake gate holds")
    return ", ".join(said[:8])


def quiet_tick(root: Path, listing: list[dict]) -> None:
    """With work open and nothing happening for 15 minutes, tell the owner once; with nothing open, nothing."""
    names = active(root) if listing else []
    last = last_activity(root, names, listing) if names else None
    if last is None or time.time() - last < QUIET_FLEET_SECONDS:
        return
    path = root / bus.ORCHESTRATOR / "quiet.json"
    if _load(path, 0) >= last:  # told since anything last happened
        return
    _store(path, time.time())
    log_for_owner(root, f"Nothing has happened in the fleet for {int((time.time() - last) // 60)} min with work open: "
                        f"{why_quiet(root, names)}. Look at `claude agents`.")
