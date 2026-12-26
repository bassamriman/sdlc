"""Fleet watcher: the loop that turns merges and messages into wakes, and alarms on stalled agents."""
from __future__ import annotations

import bus
import datetime as dt
import events
import os
import subprocess
import sys
import time
import traceback
import fleet_state
import fleet_wakes
import merges
import plugin_update
from pathlib import Path

from fleet_core import _load, _store, active, load_fleet, read_status, waves
from fleet_delivery import quiet_tick, working
from fleet_disk import warning
from fleet_single import OUTSIDE, log_for_owner, step, tell_owner
from fleet_sessions import STUCK_SECONDS, WAKEABLE, listed_sessions, quiet_seconds, session_name, session_state, wake_now
from fleet_origin import Origin, on_base, open_prs
from fleet_waves import base_sha, log_merges, orchestrate, wake_waiting


WATCH_INTERVAL = 60


STALL_SECONDS = 600


STUCK_NOTICE_SECONDS = 3600  # a slow check under load goes silent again and again


STATE_FRESH_SECONDS = 600  # what a restarted watcher still takes over from the one before it


GIT_LIMIT, IMPORT_LIMIT = 30, 60


SCRIPTS = Path(__file__).resolve().parent


def stall(root: Path, name: str, row: dict) -> tuple[str, str] | None:
    """(what identifies this stall, what to tell) for a session waiting on a human, or busy with no output past `stuck_seconds`
    while nothing of its own is at work."""
    quiet = quiet_seconds(row)
    if quiet is None:
        return None
    sid = str(row.get("sessionId"))
    opened = f"session {row['name']} ({sid[:8]}) with `claude attach {sid[:8]}` or in claude agents"
    since = time.strftime("%H:%M", time.localtime(time.time() - quiet))
    if row.get("status") == "waiting" and quiet >= STALL_SECONDS:
        return (f"{row.get('sessionId')}:{row.get('waitingFor')}",
                f"{name} has waited {int(quiet // 60)} min, since {since}, on you ({row.get('waitingFor') or 'input'}): open {opened}.")
    if row.get("status") == "busy" and quiet > load_fleet(root).get("stuck_seconds", STUCK_SECONDS) and not working(root, name, row):
        silent = (f"{name} is listed busy but last wrote to its job record at {since} ({int(quiet / 60)} min ago); no check was "
                  f"found running and no child process uses the processor. Look first: {opened}. Only if it hangs, "
                  f"`fleet.py wake {name} --force-restart --run` restarts it (the owner's call).")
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
    orchestrator's unread count, quiet messages aside (a message sent while it was busy, whose wake had no effect, is retried once it is idle)."""
    statuses = ",".join(f"{a['name']}={read_status(root, a)['status']}" for a in load_fleet(root)["agents"])
    return f"{base_sha(root, load_fleet(root))}|{statuses}|unread={len(bus.waking(root, bus.ORCHESTRATOR))}"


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
        landed = on_base(root, open_prs(root))  # before the lock, as a step does; a wake needs nothing else of the origin
        with step(root) as mine:
            if mine:
                wake_waiting(root, waves(root), run=True, origin=Origin(None, frozenset(), landed, None))
    except Exception:
        log_watch_error(root)


def same_base(last: str, now: str) -> tuple[str, str]:
    """(last, now) with a base tip the origin did not give taken from the other one: no answer is not a base move."""
    before, _, old_rest = last.partition("|")
    tip, _, rest = now.partition("|")
    if tip == "None":
        return last, f"{before}|{rest}"
    return (f"{tip}|{old_rest}" if before == "None" else last), now


def watch_tick(root: Path, last: str | None, owed: bool) -> tuple[str, bool, bool]:
    """One poll: (signature, a wake is still owed, the epic is done). With no earlier signature there is nothing to compare."""
    fleet_state.hung.clear()
    now = watch_signature(root)
    if last:
        last, now = same_base(last, now)
    listing = listed_sessions()
    stall_alarms(root, listing)
    if tight := warning(root):
        tell_owner(root, tight)
    last = last or now
    events.account_tick(root, listing)
    if events.paused(root):
        return last, owed, False  # whatever changed is looked at once a session works again
    quiet_tick(root, listing)
    unread = len(bus.waking(root, bus.ORCHESTRATOR))  # a quiet message waits for the next turn
    retry_owed(root)
    changed = now != last and (unread or now.rsplit("|", 1)[0] != last.rsplit("|", 1)[0])  # reading the messages alone wakes nobody
    released = bool(fleet_wakes.held_back(root).get("launch")) and not fleet_wakes.gated(root, "launch")
    if changed or owed or released or (unread and session_state(root, bus.ORCHESTRATOR) in WAKEABLE):
        stepped = watch_step(root) if now != last or released else {}
        if stepped.get("step_held") or stepped.get("base_overtaken"):
            return last, True, False  # the change is looked at again: the running step may have read the fleet before it
        if now.rsplit("|", 1)[0] != last.rsplit("|", 1)[0] and not bus.waking(root, bus.ORCHESTRATOR):  # a merge no message tells of
            bus.send((root, OUTSIDE), bus.ORCHESTRATOR, "Fleet: a merge or a status changed outside the sessions; run fleet.py orchestrate --run.")
            unread = len(bus.waking(root, bus.ORCHESTRATOR))
        key = fleet_wakes.unread_key(root, bus.ORCHESTRATOR)
        woke = not fleet_wakes.gated(root, "wake") and wake_now(root, bus.ORCHESTRATOR, "Fleet: something changed outside the sessions (a merge, a status or a message); run fleet.py orchestrate --run.", [key] if key else [])
        if stepped.get("epic_done"):
            return now, False, True
        owed = not woke and unread > 0  # a wake that had no effect (busy) is retried until read
    return now, owed, False


def log_watch_error(root: Path) -> None:
    write_watch_log(root, traceback.format_exc())


def write_watch_log(root: Path, text: str) -> None:
    log = root / bus.ORCHESTRATOR / "watch.log"
    log.parent.mkdir(exist_ok=True)
    with log.open("a") as f:
        f.write(f"{dt.datetime.now(dt.timezone.utc).isoformat()} {text}\n")


def plugin_git(*args: str) -> str | None:
    """git's output in the plugin folder; None when it fails or does not answer in time."""
    try:
        out = subprocess.run(["git", *args], cwd=SCRIPTS.parent, capture_output=True, text=True, timeout=GIT_LIMIT, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def plugin_commit() -> str | None:
    """The plugin's HEAD, asked of git each time (record.commit_of caches its answer); None when git does not say."""
    return plugin_git("rev-parse", "HEAD") or None


def checkout_refusal(commit: str) -> str | None:
    """Why the watcher, which runs outside every session's hooks, must not run this checkout; None when it may. Each
    question that gets no answer refuses."""
    default = "refs/remotes/origin/HEAD"  # not @{upstream}: that is any branch someone pushed
    if plugin_git("rev-parse", "--verify", "-q", default) is None:
        return f"{default} is missing (git remote set-head origin --auto sets it)"
    if plugin_git("merge-base", "--is-ancestor", commit, default) is None:
        return "it is not on the remote's default branch"
    if plugin_git("status", "--porcelain", "--untracked-files=normal") != "":
        return "the checkout has uncommitted or untracked files"
    return None


def importable() -> bool:
    """The code on disk imports in a new process; a half updated checkout does not."""
    try:
        return subprocess.run([sys.executable, "-c", "import fleet"], cwd=SCRIPTS, capture_output=True, timeout=IMPORT_LIMIT, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def reload_if_updated(root: Path, running: str | None, state: tuple[str | None, bool]) -> None:
    """Replace this process with one running the plugin's new commit. The pid stays, so watch.pid stays true."""
    now = plugin_commit()
    if running is None or now is None or now == running:
        return
    update = plugin_update.under_way(SCRIPTS.parent)
    if update == "running":  # it may still go back: look again at the next tick
        return
    stopped = "an update stopped before its check ended (fleet.py plugin --update --run finishes it)" if update else None
    if why := stopped or checkout_refusal(now) or (None if importable() else "the new code does not import"):
        tell_refused(root, now, why)  # the checkout first: importing runs its code. Looked at again after the next tick
        return
    try:
        _store(root / bus.ORCHESTRATOR / "watch.json", {"last": state[0], "owed": state[1], "at": wall_clock()})
        write_watch_log(root, f"restart: the plugin moved from {running[:12]} to {now[:12]}")
        os.execv(sys.executable, [sys.executable, str(SCRIPTS / "fleet.py"), "watch"])
    except OSError:
        log_watch_error(root)


def tell_refused(root: Path, commit: str, why: str) -> None:
    """One line per refused commit, not one per tick."""
    told = root / bus.ORCHESTRATOR / "watch.refused.json"
    if _load(told, None) != commit:
        _store(told, commit)
        write_watch_log(root, f"not restarting into {commit[:12]}: {why}")


def wall_clock() -> float:
    return dt.datetime.now(dt.timezone.utc).timestamp()


def first_state(root: Path) -> tuple[str | None, bool]:
    """(last, owed): what the watcher that restarted into this one stored, when recent; else read now."""
    state = _load(root / bus.ORCHESTRATOR / "watch.json", {})
    if wall_clock() - state.get("at", 0) < STATE_FRESH_SECONDS:
        return state.get("last"), bool(state.get("owed"))
    try:
        return watch_signature(root), False
    except Exception:  # the watcher must outlive any one bad read
        log_watch_error(root)
        return None, False


def write_status(root: Path) -> None:
    """The owner's status file, another module's work: absent is fine, and a failure never ends the watch."""
    try:
        import fleet_status  # here: the module may not exist, and broken new code of it must not stop the watcher

        if fleet_status.write(root) is False:  # it never raises: False is how it says it could not
            write_watch_log(root, "the status page could not be written")
    except ModuleNotFoundError as missing:
        if missing.name != "fleet_status":
            log_watch_error(root)
    except Exception:  # noqa: BLE001 - nothing about the page may end the watch
        log_watch_error(root)


def try_tick(root: Path, last: str | None, owed: bool) -> tuple[str, bool, bool] | None:
    """One tick and the status file; None when the tick failed, which is logged."""
    try:
        ticked = watch_tick(root, last, owed)
    except Exception:  # noqa: BLE001 - the watcher must outlive any one bad tick
        log_watch_error(root)
        ticked = None
    if not merges.ledger(root).exists():
        log_merges(root, [])  # else the page has no list of merges until something moves and a step runs
    write_status(root)
    return ticked


def watch(root: Path) -> int:
    """Background poller started by `up` and `orchestrate`: when a merge or status change happens that no hook saw (a PR merged on
    GitHub), run one orchestrate step, which wakes whoever is waiting, and wake the orchestrator. A failed poll is logged to
    orchestrator/watch.log and retried; exits when the epic is done or the fleet is gone. After a tick, also a failed one, it restarts
    itself when the plugin has a new commit."""
    running = plugin_commit()
    state = first_state(root)
    while True:
        time.sleep(WATCH_INTERVAL)
        if not (root / ".sdlc" / "fleet.json").exists():
            return 0
        if ticked := try_tick(root, *state):  # a failed one keeps the state from before it
            last, owed, done = ticked
            if done:
                return 0
            state = last, owed
        running = running or plugin_commit()
        reload_if_updated(root, running, state)
