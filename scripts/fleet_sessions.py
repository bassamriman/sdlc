"""Fleet sessions: finding a session by name, its state, and the commands that wake or stop it."""
from __future__ import annotations

import bus
import events
import contextlib
import json
import os
import re
import shlex
import subprocess
import time
from pathlib import Path

from fleet_core import _load, _store, agent_env, held, load_fleet, model_flags, repo_dir, sessions_file, shared_flag
from fleet_state import is_cleaned


def listed_sessions() -> list[dict]:
    return listing_or_none() or []


def listing_or_none() -> list[dict] | None:
    """None when claude could not be asked, which proves nothing about any session."""
    try:
        out = subprocess.run(["claude", "agents", "--json", "--all"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):  # no claude on PATH, or it hangs
        return None
    try:
        return json.loads(out.stdout) if out.returncode == 0 and out.stdout.strip() else None
    except ValueError:
        return None


def session_name(root: Path, name: str) -> str:
    return f"sdlc/{load_fleet(root)['name']}/{name}"


def session_id(root: Path, name: str, listing: list[dict] | None = None) -> str | None:
    """The real session id, found by session name (claude --bg assigns ids itself) and cached in orchestrator/sessions.json."""
    path = sessions_file(root)
    ids = _load(path, {})
    listing = listed_sessions() if listing is None else listing
    wanted = session_name(root, name)
    rows = [r for r in listing if r.get("name") == wanted and r.get("sessionId")]
    if not rows:
        return ids.get(name)  # the cache only stands in when claude cannot be listed
    live = [r["sessionId"] for r in sorted(rows, key=lambda r: r.get("startedAt", 0)) if alive(r)]
    newest = max(rows, key=lambda r: r.get("startedAt", 0))["sessionId"]  # with none running, a relaunch supersedes an older one
    chosen = ids[name] if ids.get(name) in live else live[0] if live else newest  # a newer copy never takes over a running session
    if ids.get(name) != chosen:
        ids[name] = chosen
        _store(path, ids)
    return chosen


def alive(row: dict) -> bool:
    """A listed session may be finished yet still have a live process; resuming it then forks a copy."""
    pid = row.get("pid")
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def row_of(listing: list[dict], sid: str | None) -> dict | None:
    return next((r for r in listing if sid and r.get("sessionId") == sid), None)


def session_row(root: Path, name: str) -> dict | None:
    listing = listed_sessions()
    return row_of(listing, session_id(root, name, listing))


STUCK_SECONDS = 600


STOP_LIMIT = 30  # seconds: a `claude` call that never answers would stop the watcher without a word


RESUME_LIMIT = 120


WAKEABLE = ("idle", "stopped")  # a long silent tool run reads as stuck: no wake cuts it off


def jobs_dir() -> Path:
    return Path(os.environ.get("SDLC_JOBS_DIR") or Path.home() / ".claude" / "jobs")


def job_folder(row: dict) -> Path | None:
    key = row.get("id") or str(row.get("sessionId") or "")[:8]
    return jobs_dir() / str(key) if key else None


def quiet_seconds(row: dict) -> float | None:
    """Seconds since the session's job record last changed; None when it has no record (then nothing proves it stuck)."""
    record = job_folder(row)
    if record is None:
        return None
    try:
        return time.time() - max(f.stat().st_mtime for f in record.iterdir() if f.is_file())
    except (OSError, ValueError):
        return None


def session_state(root: Path, name: str, listing: list[dict] | None = None) -> str:
    """waiting (on a human) | busy | stuck (listed busy, no new output for `stuck_seconds`) | idle (finished, process alive) | stopped (no process, or unlisted but resumable by cached id) | absent (never started)."""
    listing = listed_sessions() if listing is None else listing
    sid = session_id(root, name, listing)
    row = row_of(listing, sid)
    if row is None:
        return "stopped" if sid else "absent"  # agent view may drop a finished session; its conversation still resumes
    if row.get("status") == "waiting":  # someone may be attached: stopping it would drop the prompt
        return "waiting"
    if row.get("status") == "busy":  # `state` is the session's own last label (working, done, blocked), not liveness
        quiet = quiet_seconds(row)
        limit = load_fleet(root).get("stuck_seconds", STUCK_SECONDS)
        import fleet_delivery  # it reads session state from this module

        return "stuck" if quiet is not None and quiet > limit and not fleet_delivery.working(root, name, row) else "busy"
    return "idle" if alive(row) else "stopped"


def stop_named(root: Path, name: str) -> None:
    """Stop every live session carrying this fleet name; the kill switch of a standing agent."""
    wanted = session_name(root, name)
    for row in listed_sessions():
        if row.get("name") == wanted and row.get("sessionId") and alive(row):
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):  # a hung CLI must not hang the poller
                subprocess.run(["claude", "stop", row["sessionId"][:8]], capture_output=True, check=False, timeout=STOP_LIMIT)


def stop_and_wait(root: Path, name: str, seconds: float = 20) -> bool:
    """Stop the session's process and wait until it is gone, so a resume continues the same session instead of forking a copy."""
    sid = session_id(root, name)
    before = session_row(root, name) or {}  # its pid is watched even once the listing stops naming it
    try:
        subprocess.run(["claude", "stop", sid[:8]], capture_output=True, timeout=STOP_LIMIT)  # the CLI takes the short id; the full uuid is silently ignored
    except subprocess.TimeoutExpired:
        return False
    deadline = time.time() + seconds
    while time.time() < deadline:
        if not alive(before) and confirm_gone(root, name):
            return True
        time.sleep(1)
    return False


def confirm_gone(root: Path, name: str) -> bool:
    """True only when the sessions could be listed and none of them runs a process under this agent's session id."""
    listing = listing_or_none()
    if listing is None:
        return False
    row = row_of(listing, session_id(root, name, listing))
    return row is None or not alive(row)


def session_cwd(root: Path, name: str, sid: str) -> Path:
    """Where the session runs: its listed cwd, else the agent's clone or the orchestrator workspace. Trust is per folder, so this matters."""
    listed = next((r.get("cwd") for r in listed_sessions() if r.get("sessionId") == sid and r.get("cwd")), None)
    if listed:
        return Path(listed)
    agent = next((a for a in load_fleet(root)["agents"] if a["name"] == name), None)
    return repo_dir(root, agent) if agent else root / bus.ORCHESTRATOR


def session_flags(root: Path, name: str, fleet: dict) -> str:
    """The options a session is launched with: its fleet name, the plugin, the shared resources, model, effort and mode."""
    agent = next((a for a in fleet["agents"] if a["name"] == name), None)
    plugin = f" --plugin-dir {shlex.quote(fleet['plugin_dir'])}" if fleet.get("plugin_dir") else ""
    return f" --name {shlex.quote(session_name(root, name))}{plugin}{shared_flag(root)}{model_flags(fleet, agent)}"


def lacks_job_record(listing: list[dict], sid: str) -> bool:
    """The session was removed from the agent view (its conversation remains). An empty listing proves nothing: claude may have failed."""
    return bool(listing) and row_of(listing, sid) is None


def wake_command(root: Path, name: str, text: str) -> str | None:
    """Re-enter the agent's own session in the background with a new prompt, from its own (trusted) directory."""
    listing = listed_sessions()
    sid = session_id(root, name, listing)
    if not sid:
        return None
    fleet = load_fleet(root)
    agent = next((a for a in fleet["agents"] if a["name"] == name), None)
    env = " ".join(f"{k}={shlex.quote(v)}" for k, v in (agent_env(root, agent, fleet) if agent else {}).items())  # pinned settings back this up
    prefix = f"{env} " if env else ""
    # a listed session keeps its saved options and any flag forks a copy; one without a job record has none saved, and resumes under its own id with them
    flags = session_flags(root, name, fleet) if lacks_job_record(listing, sid) else ""
    return f"cd {shlex.quote(str(session_cwd(root, name, sid)))} && {prefix}claude --resume {sid} --bg{flags} {shlex.quote(text)}"


def wake_now(root: Path, name: str, text: str, keys: list[str] = (), *, force: bool = False) -> bool:
    """The reliable wake: never a held agent or one waiting on a human; a live session is stopped only when overdue or forced;
    once per reason key, once per cooldown; stop and wait for the process to die; then resume under the same id."""
    result = attempt_wake(root, name, text, keys, force=force)
    if result not in QUIET_RESULTS:  # the watcher asks again every minute
        events.wake(root, name, result)
    return result == "sent"


QUIET_RESULTS = ("paused", "repeat", "pending", "live", "cooldown", "running")


def attempt_wake(root: Path, name: str, text: str, keys: list[str] = (), *, force: bool = False) -> str:
    """sent, or why nothing reached the session: held, cleaned, paused, locked, busy, waiting, absent, repeat, pending, live, cooldown,
    no-command,
    not-stopped, unconfirmed, running, forked or failed."""
    import fleet_delivery  # all three read session state from this module
    import fleet_single
    import fleet_wakes

    if name in held(root):
        return "held"
    if is_cleaned(root, name):
        return "cleaned"
    if not force and keys and events.paused(root):  # no keys: a person asked
        return "paused"  # the account failed: of the fleet's own wakes only the watcher's trial starts a turn
    with fleet_wakes.lock(root, name) as mine:
        if not mine:
            return "locked"
        state = session_state(root, name)
        if state in ("waiting", "absent") or (state in ("busy", "stuck") and not force):
            return state
        live = state != "stopped"
        if live and not force and fleet_wakes.ringing(root, name):
            return "pending"
        if not force and fleet_wakes.spent(root, name, list(keys), state):
            return "repeat"
        why = "forced" if force else f"process gone: {', '.join(keys) or 'asked'}"
        if live and not force:
            why = fleet_delivery.overdue(root, name)
            if not why:
                return "live"
        timed_out = _load(fleet_wakes.ledger_file(root, name), {}).get("restart", {}).get("how") == "timeout"  # may have started
        if not force and (live or keys or timed_out) and fleet_delivery.cooling(root, name):  # a keyless resume is a human's or a rename's
            return "cooldown"
        command = wake_command(root, name, text)
        if not command:
            return "no-command"
        if live:
            if not force and (session_state(root, name) != "idle" or not fleet_delivery.overdue(root, name)):
                return "live"  # a turn or a check began while the command was built
            if not stop_and_wait(root, name):
                return "not-stopped"
            fleet_wakes.record(root, name, list(keys), "stopped")
        elif not confirm_gone(root, name):
            return "unconfirmed"
        if not live and fleet_single.live_rows(listed_sessions(), root, name):
            return "running"  # another live session carries the name: a resume would put two in one folder
        fleet_delivery.started(root, name)
        result = resume_with(command)
        if result == "timeout":
            fleet_wakes.record(root, name, ["restart"], "timeout")
            fleet_delivery.log(root, name, "restart" if live else "resume", "timeout", why)
            return "failed"
        if result == "sent":
            fleet_wakes.record(root, name, list(keys), "sent")
        fleet_delivery.log(root, name, "restart" if live else "resume", result, why)
        if result == "forked":
            fleet_delivery.tell_forked(root, name)
        return result


def resume_with(command: str) -> str:
    """Run the resume and say whether it reached the session: sent, forked, failed, or timeout (it may have started)."""
    try:
        out = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=RESUME_LIMIT)
    except subprocess.TimeoutExpired:
        return "timeout"
    copy = re.search(r"started a copy as ([0-9a-f]+)", out.stderr + out.stdout)
    if copy:  # the original was still alive after all: discard the fork, keep the identity clean
        for verb in ("stop", "rm"):
            with contextlib.suppress(subprocess.TimeoutExpired):
                subprocess.run(["claude", verb, copy.group(1)], capture_output=True, timeout=STOP_LIMIT)
        return "forked"
    return "sent" if out.returncode == 0 else "failed"


def is_duplicate(root: Path, agent: str, sid: str) -> bool:
    """Another session under this agent's fleet name while its real one is known; an unknown real id (empty or partial
    lookup) means nothing of it is pruned, and the orchestrator is never pruned."""
    known = session_id(root, agent)
    return known is not None and sid != known and agent != bus.ORCHESTRATOR
