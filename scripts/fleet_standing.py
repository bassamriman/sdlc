"""Standing agents: poll a source in plain Python (no tokens while nothing is new), keep the ledger, and start one triage
session for new reports. Step 1 reads and proposes; it changes no code. CLI: fleet.py standing [status|once|run|plist]."""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import string
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape

import fleet_disk
import fleet_standing_ledger as ledger
import fleet_standing_triage as triage
import gates
from fleet_core import _load, _store, held, load_fleet
from fleet_sessions import stop_named
from fleet_standing_config import Standing, parse
from fleet_standing_sources import ROW_CAP, SourceError, fetch
from fleet_watch import log_for_owner

TRIAGE_LIMIT = dt.timedelta(hours=2)
TICK = 30
USAGE = "usage: fleet.py standing [status|once|run|plist]"


def home(root: Path) -> Path:
    return root / ".sdlc" / "standing"


def folder(root: Path, name: str) -> Path:
    return home(root) / name


def stopped(root: Path, name: str) -> bool:
    """The kill switch: pause, the agent's stop file, or the one for every standing agent."""
    return name in held(root) or (root / ".sdlc" / "standing.stop").exists() or (home(root) / f"{name}.stop").exists()


@dataclass
class Poll:
    """One look at one standing agent's source; memory is what survives to the next one."""
    root: Path
    fleet: dict
    agent: Standing
    now: dt.datetime
    memory: dict = field(default_factory=dict)

    @property
    def folder(self) -> Path:
        return folder(self.root, self.agent.name)

    def tell(self, text: str) -> None:
        """For the owner only: the text comes from outside reports, which must never wake the orchestrator."""
        log_for_owner(self.root, f"standing {self.agent.name}: {text}")


@contextlib.contextmanager
def only_one(poll: Poll):
    poll.folder.mkdir(parents=True, exist_ok=True)
    with (poll.folder / "lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def tell_once(root: Path, memory: dict, text: str) -> None:
    key = re.sub(r"(launch refused:[^\n]*?)[\d.]+[^\n]*(\n.*)?$", r"\1", text, flags=re.S)  # a refusal's kind: its sizes move on every poll
    if key not in memory.setdefault("told", []):
        memory["told"].append(key)
        log_for_owner(root, f"standing {text}")


def give_back(poll: Poll) -> None:
    """The kill switch also ends a triage in flight; its reports wait, without costing them a try."""
    book = ledger.load(poll.folder / "ledger.json")
    ids = [i for flight in book.flights().values() for i in flight]
    if not ids:
        return
    stop_named(poll.root, poll.agent.name)
    book.unclaim(ids)
    book.save()


def named(ids: list) -> str:
    """Report ids come from outside, so only plain ones are repeated in a message that agents read."""
    plain = [i for i in ids if re.fullmatch(r"[\w.-]{1,64}", i)]
    odd = len(ids) - len(plain)
    return ", ".join([*plain[:5], *([f"{odd} more with unusual ids"] if odd else [])])


def finish(poll: Poll, book: ledger.Ledger, ids: list) -> None:
    batch = triage.batch_folder(triage.Job(poll.root, poll.fleet, poll.agent), book.entries[ids[0]]["batch"])
    for ident in ids:
        written = (batch / triage.proposal_name(ident)).exists()
        book.entries[ident]["state"] = (ledger.State.PROPOSED if written else ledger.State.TRIAGED).value
    poll.tell(f"{len(ids)} report(s) triaged, digest at {batch / 'digest.md'}")


def expire(poll: Poll, book: ledger.Ledger, ids: list) -> None:
    stop_named(poll.root, poll.agent.name)
    book.release(ids)
    given_up = [i for i in ids if book.entries[i]["attempts"] >= ledger.ATTEMPTS]
    if given_up:
        poll.tell(f"no digest after {ledger.ATTEMPTS} tries for report(s) {named(given_up)}; see its sessions")


def collect(poll: Poll, book: ledger.Ledger) -> None:
    """Close each batch in flight once its digest exists; give its reports back when the session took too long."""
    job = triage.Job(poll.root, poll.fleet, poll.agent)
    for batch_id, ids in book.flights().items():
        if (triage.batch_folder(job, batch_id) / "digest.md").exists():
            finish(poll, book, ids)
        elif poll.now - dt.datetime.fromisoformat(book.entries[ids[0]]["claimed"]) > TRIAGE_LIMIT:
            expire(poll, book, ids)
    book.save()


def take_new(poll: Poll, book: ledger.Ledger) -> None:
    found = fetch(poll.agent.source, poll.root)
    if len(found) >= ROW_CAP:
        tell_once(poll.root, poll.memory, f"{poll.agent.name}: the source returns {ROW_CAP} rows or more, so some may never be read; narrow it")
    reports = [r for r in found if r.id not in book.entries]
    if reports:
        book.add(reports, ledger.open_reports(poll.agent.repo, poll.agent.name), poll.now)
        book.save()


def blocked_launch(root: Path, fleet: dict) -> str | None:
    if gates.current_of(fleet)["launch"] != "auto":
        return "the launch gate is not auto, so no triage session starts unattended"
    return fleet_disk.refusal(root)


def launch(poll: Poll, book: ledger.Ledger, ids: list) -> str:
    """The claim is saved first: a crash from here on waits out the time limit instead of launching twice."""
    batch_id = poll.now.strftime("%Y%m%dT%H%M%S")
    book.claim(ids, batch_id, poll.now)
    book.save()
    try:
        triage.launch(triage.Job(poll.root, poll.fleet, poll.agent), batch_id, {i: book.entries[i] for i in ids})
    except SourceError:
        stop_named(poll.root, poll.agent.name)  # a launch that timed out may still have started
        book.unclaim(ids)
        book.save()
        raise
    poll.memory["told"] = []
    return "launched"


def start(poll: Poll, book: ledger.Ledger, ids: list) -> str:
    why = blocked_launch(poll.root, poll.fleet)
    if why:
        tell_once(poll.root, poll.memory, f"{poll.agent.name}: {why}")
        return "held"
    if stopped(poll.root, poll.agent.name):  # a pause may have landed while the source was read
        return "paused"
    return launch(poll, book, ids)


def step(poll: Poll) -> str:
    book = ledger.load(poll.folder / "ledger.json")
    collect(poll, book)
    take_new(poll, book)
    if book.flights():
        return "waiting"
    ids = book.waiting(poll.agent.batch, poll.agent.limits.items_per_day, poll.now)
    return start(poll, book, ids) if ids else "idle"


def failed(poll: Poll, why: SourceError) -> str:
    with (poll.folder / "errors.log").open("a") as log:
        log.write(f"{poll.now.isoformat()} {why}\n")
    tell_once(poll.root, poll.memory, f"{poll.agent.name}: {why}")
    return "error"


def attempt(poll: Poll) -> str:
    try:
        if stopped(poll.root, poll.agent.name):
            give_back(poll)
            return "paused"
        return step(poll)
    except SourceError as why:
        return failed(poll, why)


def poll_once(poll: Poll) -> str:
    """paused | busy | idle | waiting | held | launched | error. A failure is logged and told to the owner once."""
    with only_one(poll) as mine:
        if not mine:
            return "busy"
        kept = poll.folder / "poll.json"
        poll.memory = _load(kept, {})
        try:
            return attempt(poll)
        finally:
            _store(kept, poll.memory)


def log_error(root: Path) -> None:
    home(root).mkdir(parents=True, exist_ok=True)
    with (home(root) / "poller.log").open("a") as log:
        log.write(f"{dt.datetime.now(dt.timezone.utc).isoformat()} {traceback.format_exc()}")  # noqa: UP017 (3.9)


def report_config(root: Path, errors: list) -> None:
    home(root).mkdir(parents=True, exist_ok=True)
    memory = _load(home(root) / "config.json", {})
    for error in errors:
        tell_once(root, memory, f"config: {error}")
    _store(home(root) / "config.json", memory)


def poll_logged(poll: Poll) -> None:
    try:
        poll_once(poll)
    except Exception:  # noqa: BLE001 (one agent's surprise must not end the others)
        log_error(poll.root)


def tick(root: Path, due: dict, clock: float) -> float:
    """Poll every standing agent whose interval has passed; fleet.json is read again each time. Returns the seconds to sleep."""
    fleet = load_fleet(root)
    agents, errors = parse(fleet)
    report_config(root, errors)
    for agent in agents:
        if clock >= due.get(agent.name, clock):
            due[agent.name] = clock + agent.poll_seconds
            poll_logged(Poll(root, fleet, agent, dt.datetime.now(dt.timezone.utc)))  # noqa: UP017 (3.9)
    return TICK


def run(root: Path) -> int:
    """Never returns: a failure is logged and the next tick tries again. launchd restarts the process if it dies."""
    due: dict = {}
    while True:
        try:
            pause = tick(root, due, time.monotonic())
        except Exception:  # noqa: BLE001 (the loop never ends)
            log_error(root)
            pause = TICK
        time.sleep(pause)


def described(root: Path, agent: Standing) -> dict:
    book = ledger.load(folder(root, agent.name) / "ledger.json")
    states = [e["state"] for e in book.entries.values()]
    return {"paused": stopped(root, agent.name), "reports": {s: states.count(s) for s in sorted(set(states))},
            "merge": agent.merge, "inflight": next(iter(book.flights()), None)}


def status(root: Path) -> dict:
    agents, errors = parse(load_fleet(root))
    report = {agent.name: described(root, agent) for agent in agents}
    return {**report, **({"errors": errors} if errors else {})}


def plist(root: Path) -> str:
    """The launchd job that restarts `standing run`; the owner installs it, the plugin never does."""
    scripts = Path(__file__).resolve().parent
    epic = re.sub(r"[^\w.-]+", "-", load_fleet(root)["name"]).strip("-")
    values = {"label": f"com.sdlc.standing.{epic}", "root": str(root), "env_file": str(root / ".sdlc" / "standing.env"),
              "python": sys.executable, "fleet_py": str(scripts / "fleet.py"), "path": os.environ.get("PATH", "/usr/bin:/bin"),
              "log": str(home(root) / "launchd.log")}
    template = string.Template((scripts.parent / "templates" / "standing.plist").read_text())
    return template.substitute({k: escape(v) for k, v in values.items()})


def cli(root: Path, args: list[str]) -> int:
    cmd = args[0] if args else "status"
    if cmd == "plist":
        home(root).mkdir(parents=True, exist_ok=True)
        print(plist(root), end="")
        return 0
    if cmd == "run":
        return run(root)
    if cmd not in ("status", "once"):
        print(USAGE, file=sys.stderr)
        return 2
    if cmd == "once":
        tick(root, {}, time.monotonic())
    print(json.dumps(status(root), indent=2))
    return 0
