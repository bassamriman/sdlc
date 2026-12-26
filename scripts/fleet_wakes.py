"""One wake per reason: a per-agent lock, a ledger of the reason keys that already reached a session, and the ring that asks
the sending session to deliver with SendMessage, so an idle session is not stopped at all. Keys: unread:<ts>, deps:<prs>,
landed:<pr>, stalled:<head>, gate:<gate>:<head>, behind:<tip>."""
from __future__ import annotations

import bus
import contextlib
import events
import fcntl
import fleet_sessions
import gates
import os
import subprocess
import sys
import time
from pathlib import Path

from fleet_core import _load, _store, deps, load_fleet, parked, read_status, repo_dir
from fleet_single import BUSY, log_for_owner, step, unlisted
from fleet_state import agent_saved, is_cleaned


RING_GRACE = 120


RING_AGAIN = 300  # a session no wake ever stops is asked for again: one lost ring must not mean for ever


KEPT = 200


RETRY_FIRST, RETRY_CAP = 900, 7200


TELL_AT = 3


def ledger_file(root: Path, name: str) -> Path:
    return root / bus.ORCHESTRATOR / "wakes" / f"{name}.json"


@contextlib.contextmanager
def lock(root: Path, name: str):
    """Every wake runs inside this: yields False when another step holds the fleet, or another process is waking this agent."""
    with step(root) as free:
        if not free:
            print(f"{BUSY}; {name} was not woken", file=sys.stderr)
            yield False
            return
        with agent_lock(root, name) as mine:
            yield mine and not unlisted(root, name)


@contextlib.contextmanager
def agent_lock(root: Path, name: str):
    path = ledger_file(root, name).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def gated(root: Path, gate: str) -> bool:
    """The gate is not auto as fleet.json says now: nothing the fleet does by itself may act under it. A file that cannot be
    read raises, so nothing acts; with no file there is no fleet and no gate was set."""
    try:
        fleet = load_fleet(root)
    except FileNotFoundError:
        return False
    return gates.current_of(fleet)[gate] != "auto"


def held_back_file(root: Path) -> Path:
    return root / bus.ORCHESTRATOR / "held_back.json"


def held_back(root: Path) -> dict:
    """What a gate kept the fleet from doing by itself: {"launch": [names], "wake": {name: reason keys}}."""
    found = _load(held_back_file(root), {})
    return found if isinstance(found, dict) else {}


def hold_back(root: Path, verb: str, what) -> None:
    before = held_back(root)
    if before.get(verb, type(what)()) != what:
        held_back_file(root).parent.mkdir(exist_ok=True)
        _store(held_back_file(root), {**before, verb: what})


def command_of(verb: str, name: str) -> str:
    return f"fleet.py {verb} {name} --run"


def held_commands(root: Path) -> list[str]:
    held = held_back(root)
    return [command_of(verb, name) for verb in ("launch", "wake") for name in held.get(verb, [])]


def hold_wakes(root: Path, waiting: dict) -> None:
    """The whole list of held wakes, as of now. The orchestrator's own stops the fleet, so the owner is alarmed once for it;
    never on the orchestrator's bus, which would be one more message to wake it for."""
    told = bus.ORCHESTRATOR in held_back(root).get("wake", {})
    hold_back(root, "wake", waiting)
    if bus.ORCHESTRATOR in waiting and not told:
        log_for_owner(root, "the wake gate is ask and the orchestrator has something to act on, so the fleet waits for you: "
                      f"{command_of('wake', bus.ORCHESTRATOR)}")


def unread_key(root: Path, name: str) -> str | None:
    newest = bus.newest_unread(root, name)
    return f"unread:{newest}" if newest else None


def head(repo: Path) -> str:
    try:
        return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    except OSError:
        return ""


class Reason(str):
    """Why an agent is woken, with the ledger key that makes it happen once."""

    def __new__(cls, text: str, key: str | None):
        reason = super().__new__(cls, text)
        reason.key = key
        return reason


def dependency_prs(root: Path, name: str) -> str:
    """The merge dependencies' PRs (their names when unknown), the identity of "every dependency landed"."""
    agents = {a["name"]: a for a in load_fleet(root)["agents"]}
    on = deps(agents[name], "merge") if name in agents else []
    return ",".join(sorted(str(read_status(root, agents[d])["pr"] or d) for d in on if d in agents))


def keys_of(reasons: list) -> list[str]:
    return [r.key for r in reasons if getattr(r, "key", None)]


def agent_head(root: Path, name: str) -> str:
    agent = next((a for a in load_fleet(root)["agents"] if a["name"] == name), None)
    return head(repo_dir(root, agent)) if agent else ""


def done_reasons(root: Path, name: str) -> list[str]:
    """What a finished agent still owes: unread messages, and /sdlc:pr done when its own saved line does not say done."""
    agent = next(a for a in load_fleet(root)["agents"] if a["name"] == name)
    if is_cleaned(root, name):
        return []  # nothing can run there
    key = unread_key(root, name)
    reasons = [Reason("you have unread fleet messages", key)] if key else []
    if not agent_saved(root, agent).startswith("done"):
        reasons.append(Reason("your PR merged: run /sdlc:pr done", f"landed:{read_status(root, agent)['pr']}"))
    return reasons


def _used(entry: dict | None, state: str) -> bool:
    """sent: the resume ran; a session with no process that still has the reason after the retry time never acted on it. stopped: the one stop is used up, only a process-less session may still be resumed. asked: the sender's
    session was asked to ring and has RING_GRACE to do it, which delivers nothing by itself ("rung" in older ledgers)."""
    if entry is None:
        return False
    if entry["how"] == "stopped":
        return state in ("idle", "stuck")
    if entry["how"] in ("asked", "rung"):
        return state != "stopped" and time.time() - entry["at"] < RING_GRACE
    wait = min(RETRY_FIRST * 2 ** (entry.get("tries", 1) - 1), RETRY_CAP)
    return state != "stopped" or time.time() - entry["at"] < wait


def spent(root: Path, name: str, keys: list[str], state: str) -> bool:
    """True when every reason already had its wake; no keys (a human's wake) is never spent."""
    seen = _load(ledger_file(root, name), {})
    return bool(keys) and all(_used(seen.get(k), state) for k in keys)


def ringing(root: Path, name: str) -> bool:
    """A sender was just asked to deliver to this agent: no wake of any key stops it meanwhile."""
    return any(e["how"] in ("asked", "rung") and time.time() - e["at"] < RING_GRACE for e in _load(ledger_file(root, name), {}).values())


def record(root: Path, name: str, keys: list[str], how: str) -> None:
    if not keys:
        return
    path = ledger_file(root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".write").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)  # ring() writes without the wake lock
        before = _load(path, {})
        tries = {k: before.get(k, {}).get("tries", 0) + (how == "sent") for k in keys}
        seen = {**before, **{k: {"how": how, "at": time.time(), "tries": tries[k]} for k in keys}}
        _store(path, dict(list(seen.items())[-KEPT:]))
    if how == "sent" and TELL_AT in tries.values():
        tell_unreachable(root, name, [k for k, n in tries.items() if n == TELL_AT])


def tell_unreachable(root: Path, name: str, keys: list[str]) -> None:
    from fleet_watch import log_for_owner, tell_owner  # fleet_watch imports this module

    (log_for_owner if name == bus.ORCHESTRATOR else tell_owner)(root, f"{name} cannot be reached: resumed {TELL_AT} times for {', '.join(keys)} and each session ended without acting "
                     f"(a usage limit or a crash). Open it in `claude agents`, or fleet.py wake {name} --run once it can work.")


def forget(root: Path, name: str) -> None:
    ledger_file(root, name).unlink(missing_ok=True)


def turn_ended(root: Path, name: str, listing: list[dict] | None) -> bool:
    """The listing can say busy long after a turn ended, while a background task of the session's runs. Its job record says
    whether a turn is under way."""
    listing = fleet_sessions.listed_sessions() if listing is None else listing
    row = fleet_sessions.row_of(listing, fleet_sessions.session_id(root, name, listing))
    folder = fleet_sessions.job_folder(row) if row else None
    found = _load(folder / "state.json", {}) if folder else {}
    return isinstance(found, dict) and found.get("tempo") in ("idle", "blocked")


def ring(root: Path, name: str, listing: list[dict] | None = None) -> str | None:
    """The line that asks the calling Claude session to deliver to a live recipient with SendMessage, which starts a turn
    without stopping it. None when no session is there to send, peers need a yes, the recipient's turn is under way, or this
    message had its ring (another would renew the grace for ever; a session listed busy after its turn is asked again)."""
    key = unread_key(root, name)
    if events.paused(root) or name in parked(root) or is_cleaned(root, name) or not key or not os.environ.get("CLAUDECODE") or gates.current_of(load_fleet(root))["message"] != "auto":
        return None
    before = _load(ledger_file(root, name), {}).get(key)
    if before and (before["how"] not in ("asked", "rung") or time.time() - before["at"] < RING_AGAIN):
        return None
    state = fleet_sessions.session_state(root, name, listing)
    ended = state in ("busy", "stuck") and turn_ended(root, name, listing)
    if not ended and (state != "idle" or before):  # an idle one has one ring per message: a resume follows
        return None
    record(root, name, [key], "asked")
    return (f'[fleet bus] {name} is idle: deliver now with the SendMessage tool, to="{fleet_sessions.session_name(root, name)}", '
            'message="Fleet: new bus message for you; act on it. Save only if your status changed."')
