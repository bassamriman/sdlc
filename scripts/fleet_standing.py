"""Standing agents: poll a source in plain Python (no tokens while nothing is new), keep the ledger, and start one triage
session for new reports. Step 1 reads and proposes; it changes no code. CLI: fleet.py standing [run|once|status|plist]."""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import subprocess
from pathlib import Path

import gates
import fleet_disk
import fleet_standing_ledger as ledger
import fleet_standing_triage as triage
from fleet_core import _load, _store, held
from fleet_sessions import alive, listed_sessions, session_name
from fleet_standing_config import Standing
from fleet_standing_sources import SourceError, fetch
from fleet_watch import tell_owner

TRIAGE_LIMIT = dt.timedelta(hours=2)


def home(root: Path) -> Path:
    return root / ".sdlc" / "standing"


def folder(root: Path, name: str) -> Path:
    return home(root) / name


def stopped(root: Path, name: str) -> bool:
    """The kill switch: pause, the agent's stop file, or the one for every standing agent."""
    return name in held(root) or (root / ".sdlc" / "standing.stop").exists() or (home(root) / f"{name}.stop").exists()


@contextlib.contextmanager
def only_one(root: Path, name: str):
    folder(root, name).mkdir(parents=True, exist_ok=True)
    with (folder(root, name) / "lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def tell_once(root: Path, name: str, state: dict, text: str) -> None:
    if text not in state.setdefault("told", []):
        state["told"].append(text)
        tell_owner(root, f"standing {name}: {text}")


def stop_sessions(root: Path, name: str) -> None:
    wanted = session_name(root, name)
    for row in listed_sessions():
        if row.get("name") == wanted and row.get("sessionId") and alive(row):
            subprocess.run(["claude", "stop", row["sessionId"][:8]], capture_output=True)


def collect(root: Path, name: str, state: dict, entries: dict, now: dt.datetime) -> None:
    """Close the batch in flight once its digest exists; give its reports back when the session took too long."""
    flight = state.get("inflight")
    if not flight:
        return
    batch, ids = Path(flight["batch"]), [i for i in flight["ids"] if i in entries]
    if (batch / "digest.md").exists():
        for ident in ids:
            written = (batch / triage.proposal_name(ident)).exists()
            entries[ident]["state"] = (ledger.State.PROPOSED if written else ledger.State.TRIAGED).value
        tell_owner(root, f"standing {name}: {len(ids)} report(s) triaged, digest at {batch / 'digest.md'}")
    elif now - dt.datetime.fromisoformat(flight["started"]) > TRIAGE_LIMIT:
        stop_sessions(root, name)
        ledger.release(entries, ids)
        given_up = [i for i in ids if entries[i]["attempts"] >= ledger.ATTEMPTS]
        if given_up:
            tell_owner(root, f"standing {name}: no digest after {ledger.ATTEMPTS} tries for report(s) {', '.join(given_up)[:200]}; see its sessions")
    else:
        return
    del state["inflight"]


def blocked_launch(root: Path, fleet: dict) -> str | None:
    if gates.current_of(fleet)["launch"] != "auto":
        return "the launch gate is not auto, so no triage session starts unattended"
    return fleet_disk.refusal(root)


def step(root: Path, fleet: dict, agent: Standing, state: dict, now: dt.datetime) -> str:
    path = folder(root, agent.name) / "ledger.json"
    entries = ledger.load(path)
    collect(root, agent.name, state, entries, now)
    ledger.save(path, entries)
    reports = [r for r in fetch(agent.source, root) if r.id not in entries]
    if reports:
        ledger.add(entries, reports, ledger.open_reports(agent.repo, agent.name), now)
        ledger.save(path, entries)
    if "inflight" in state:
        return "waiting"
    ids = ledger.waiting(entries, agent.batch, agent.limits.items_per_day, now)
    if not ids:
        return "idle"
    why = blocked_launch(root, fleet)
    if why:
        tell_once(root, agent.name, state, why)
        return "held"
    batch_id = now.strftime("%Y%m%dT%H%M%S")
    batch = triage.launch(root, fleet, agent, batch_id, entries, ids)
    ledger.claim(entries, ids, batch_id, now)
    ledger.save(path, entries)
    state.update(inflight={"batch": str(batch), "ids": ids, "started": now.isoformat()}, told=[])
    return "launched"


def poll_once(root: Path, fleet: dict, agent: Standing, now: dt.datetime) -> str:
    """paused | busy | idle | waiting | held | launched | error. A failure is logged and told to the owner once."""
    if stopped(root, agent.name):
        return "paused"
    with only_one(root, agent.name) as mine:
        if not mine:
            return "busy"
        state_file = folder(root, agent.name) / "state.json"
        state = _load(state_file, {})
        try:
            return step(root, fleet, agent, state, now)
        except SourceError as why:
            with (folder(root, agent.name) / "errors.log").open("a") as log:
                log.write(f"{now.isoformat()} {why}\n")
            tell_once(root, agent.name, state, str(why))
            return "error"
        finally:
            _store(state_file, state)
