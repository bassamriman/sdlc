"""Who gets the next free check slot: a land before every check, then whoever has waited longest.

A waiter's place is a file of its own in the slots folder, held with a lock. The lock goes with the process, so a dead waiter's
place is free at once; a process number used again cannot hold it. A live waiter touches its file at every look, and one that
stopped doing so is passed over until it moves again. The slot's own lock stays the truth: the order only says who tries."""
from __future__ import annotations

import fcntl
import json
import os
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

RANKS = {"land": 0, "check": 1}
PLACE = re.compile(r"wait-\d+-\d+-\d+\.lock")
WAIT_REPEAT_S = 60
HEAD_POLL_S = 0.1  # the first in line looks often, so an older copy that looks once a second rarely gets there first
POLL_S = 0.5
STALE_S = 30  # a place untouched for this long, as this process saw it, belongs to a waiter that hangs


def read_holder(path: Path) -> dict:
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def slot_limit(fleet_root: Path) -> int | None:
    """fleet.json "check_slots": a value that is not a positive number tightens to one. Unset: a fleet of more than three agents
    gets cores divided by four (at least one), a smaller fleet is unlimited."""
    import fleet  # lazy: fleet imports fleet_land, which imports this module

    spec = fleet._load(fleet_root / ".sdlc" / "fleet.json", {})
    value = spec.get("check_slots")
    if value is None:
        return max(1, (os.cpu_count() or 1) // 4) if len(spec.get("agents", [])) > 3 else None
    return value if type(value) is int and value > 0 else 1


def try_lock(path: Path):
    """The open, exclusively locked file, or None when another check holds it."""
    handle = path.open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except BlockingIOError:
        handle.close()
        return None


def said_of(value) -> str:
    """A field of a file others write, fit for one line of output."""
    return "".join(c for c in str(value) if c.isprintable())[:60]


def held_by(folder: Path, slot: int) -> str:
    holder = read_holder(folder / f"{slot}.lock")
    since = holder.get("since")
    if type(since) not in (int, float):
        return f"slot {slot} is held by an unknown agent"
    at = time.strftime("%H:%M", time.localtime(since))
    return f"slot {slot} is held by {said_of(holder.get('agent'))} since {at} (pid {said_of(holder.get('pid'))})"


def order_of(path: Path) -> tuple[int, ...]:
    """(rank, arrival, pid) from a place's name."""
    return tuple(int(part) for part in path.stem.split("-")[1:])


def abandoned(path: Path) -> bool:
    """Nothing holds this place: it is removed. A shared lock, so two who look at once do not take each other for the owner."""
    try:
        with path.open() as handle:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            path.unlink()
    except BlockingIOError:
        return False
    except OSError:
        pass  # gone, or nothing that can be read: it is nobody's turn
    return True


class Turn(NamedTuple):
    """Who waits: a "check" or a "land", and since when (time_ns); None means from now."""
    kind: str
    arrived: int | None = None


class Place:
    """This process's place in the queue, for as long as it waits."""

    def __init__(self, folder: Path, turn: Turn) -> None:
        self.folder, self.seen, kind = folder, {}, turn.kind
        self.path = folder / f"wait-{RANKS[kind]}-{turn.arrived or time.time_ns()}-{os.getpid()}.lock"
        new = folder / f".new-{os.getpid()}"
        self.handle = new.open("w")  # locked before it gets its name: a place is never seen unheld while its owner lives
        fcntl.flock(self.handle, fcntl.LOCK_EX)
        self.handle.write(json.dumps({"agent": os.environ.get("SDLC_AGENT_NAME") or "unknown", "pid": os.getpid(), "since": time.time(), "waits": kind}))
        self.handle.flush()
        new.replace(self.path)

    def moving(self, path: Path) -> bool:
        """By this process's own clock, so a changed wall clock or a sleeping machine makes nobody look hung."""
        try:
            touched = path.stat().st_mtime_ns
        except FileNotFoundError:
            return False
        before = self.seen.get(path.name)
        if before is None or before[0] != touched:
            self.seen[path.name] = (touched, time.monotonic())
            return True
        return time.monotonic() - before[1] < STALE_S

    def ahead(self) -> list[Path]:
        """The places before this one whose owners are alive and moving, first first; this one is touched on the way."""
        os.utime(self.handle.fileno())
        mine = order_of(self.path)
        places = (p for p in self.folder.glob("wait-*.lock") if PLACE.fullmatch(p.name) and p.is_file())  # not a stray entry
        before = sorted((p for p in places if order_of(p) < mine), key=order_of)
        return [p for p in before if not abandoned(p) and self.moving(p)]

    def leave(self) -> None:
        self.path.unlink(missing_ok=True)
        self.handle.close()


def span(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes}m {rest}s" if minutes else f"{rest}s"


def place_line(ahead: list[Path]) -> str:
    if not ahead:
        return "WAIT: place 1 in the queue, next to run"
    others = [read_holder(path) for path in ahead]
    named = ", ".join(f"{said_of(o.get('waits'))} of {said_of(o.get('agent'))} (pid {said_of(o.get('pid'))})" for o in others)
    return f"WAIT: place {len(ahead) + 1} in the queue, behind {named}"


class Line(NamedTuple):
    """What is waited for: where the places are, the locks that give the turn, and what to say of who holds them."""
    places: Path
    locks: list[Path]
    held: Callable[[], list[str]]


def take_turn(line: Line, turn: Turn):
    """One of the line's locks, held, when it is this waiter's turn. Until then it says at once, then once a minute, who holds
    them and which place it has; after a wait it says that it starts."""
    place, said, began = Place(line.places, turn), None, time.monotonic()
    try:
        while True:
            ahead = place.ahead()
            if not ahead and (handle := next(filter(None, map(try_lock, line.locks)), None)):
                if said is not None:
                    print(f"START: waited {span(time.monotonic() - began)}", flush=True)
                return handle
            if said is None or time.monotonic() - said >= WAIT_REPEAT_S:
                print("\n".join([*line.held(), place_line(ahead)]), flush=True)
                said = time.monotonic()
            time.sleep(POLL_S if ahead else HEAD_POLL_S)
    finally:
        place.leave()


def acquire_slot(folder: Path, limit: int, turn: Turn | None = None):
    """A free slot's locked file, taken in the order of the queue."""
    locks = [folder / f"{i}.lock" for i in range(limit)]

    def held() -> list[str]:
        busy = []
        for slot, lock in enumerate(locks):
            handle = try_lock(lock)
            if handle:
                handle.close()
            else:
                busy.append(held_by(folder, slot))
        return ["WAIT: " + ", ".join(busy)] if busy else []

    return take_turn(Line(folder, locks, held), turn or Turn("check"))
