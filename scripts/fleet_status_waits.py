"""The status page's "Waits on you": what only the owner can move, oldest first, each with one command. A source that
cannot be read is said; it never hides another line. Python 3.9+."""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import NamedTuple

import bus
import decisions
import fleet_disk
import fleet_wakes
import gates
import trust
from fleet_core import (
    _load,
    launched_file,
    parked,
    reaped_file,
    repo_dir,
    sessions_file,
)
from fleet_refusals import refusal_file
from fleet_saved import saved_in
from fleet_sessions import alive, listing_or_none, quiet_seconds, session_name
from fleet_single import just_started, live_rows
from fleet_state import agent_saved
from fleet_store import store_dir

SHORT_ID = re.compile(r"[\w-]+")
MOST_WAITING = 12
MOST_ANSWERED = 5
LONGEST_REASON = 100
REMEDY = re.escape("see what can be freed with fleet.py du, fleet.py cleanup and fleet.py sweep, then launch again")
SIZE = r"[\d.]+ ?\w{1,3}"
# only the plugin's own wording reaches the page: the file sits where a session could write a command of its own
FLOOR_REFUSAL = re.compile(rf"launch refused: {SIZE} free, under the [\d.]+ GB floor \(limits\.free_gb\); {REMEDY}")
CAP_REFUSAL = re.compile(rf"launch refused: the fleet uses {SIZE}, its cap is limits\.disk_gb=[\d.]+; {REMEDY}")


class Item(NamedTuple):
    key: str
    agent: str | None  # at most one line per agent: the first source to name it wins
    at: float | None  # the source's own time, when it has one
    text: str


class Look(NamedTuple):
    """What the sources share: one session listing, and the agents that may wait."""

    root: Path
    fleet: dict
    now: float
    listed: bool
    rows: list
    awake: dict  # agents neither paused nor retired
    broken: list  # what could not be read, as lines
    unsure: list  # key prefixes of what could not be read


def stamp(at: float) -> str:
    return dt.datetime.fromtimestamp(at).astimezone().strftime("%Y-%m-%d %H:%M %Z")


def mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def capped(lines: list[str], most: int) -> list[str]:
    return lines if len(lines) <= most else [*lines[:most], f"and {len(lines) - most} more"]


def unreadable(label: str, error: BaseException) -> str:
    return f"{label} could not be read ({type(error).__name__})"


def row_for(look: Look, name: str) -> dict | None:
    """The agent's row, by its recorded session id, else by its fleet name; read only, so nothing is recorded here."""
    sid, fleet_name = _load(sessions_file(look.root), {}).get(name), session_name(look.root, name)
    found = [r for r in look.rows if sid and r.get("sessionId") == sid] or [r for r in look.rows if r.get("name") == fleet_name]
    return max(found, key=lambda r: r.get("startedAt") or 0) if found else None


def attach(sid: object) -> str:
    short = str(sid or "")[:8]
    return f"`claude attach {short}`" if SHORT_ID.fullmatch(short) else "open it in `claude agents`"


def quiet_since(look: Look, row: dict) -> float | None:
    quiet = quiet_seconds(row)
    return None if quiet is None else look.now - quiet


def not_started(look: Look, name: str) -> bool:
    """Still waiting for a session to do its first work: never launched, or launched and nothing saved yet."""
    agent = look.awake.get(name)
    return bool(agent) and name not in _load(reaped_file(look.root), {}) and (name not in _load(launched_file(look.root), []) or not (repo_dir(look.root, agent) / ".sdlc" / "context.md").exists())


def untrusted_items(look: Look) -> list[Item]:
    path = look.root / bus.ORCHESTRATOR / "untrusted.json"
    asked = json.loads(path.read_text()) if path.exists() else []
    if not asked:
        return []
    known = trust.projects().get("projects") or {}
    folders = [f for f in asked if not (known.get(f) or {}).get(trust.KEY)]  # the file outlives the owner's yes
    if not folders:
        return []
    # no git here, which could hang the watcher: a worktree is looked up as its own folder or as its store
    names = [a["name"] for a in look.fleet["agents"]
             if {str(repo_dir(look.root, a).resolve()), str(store_dir(look.root, a).resolve())} & set(folders)]
    if names and not (names := [n for n in names if not_started(look, n)]):
        return []  # nobody is waiting to launch there any more
    who = ", ".join(names) or f"{len(folders)} folder(s)"
    fix = "run `fleet.py trust --run` in your own terminal" if trust.allowed(look.fleet) else "trust it by running `claude` in it"
    return [Item(f"untrusted:{who}", None, mtime(path), f"{who}: untrusted folder; {fix}")]


def refused_items(look: Look) -> list[Item]:
    path = refusal_file(look.root)
    if not path.exists() or not any(not_started(look, name) for name in look.awake):
        return []
    said = next(iter(path.read_text().splitlines()), "")
    floor = fleet_disk.limit(look.fleet, "free_gb", fleet_disk.FREE_GB)
    if FLOOR_REFUSAL.fullmatch(said):
        free = fleet_disk.free_bytes(look.root)
        if free is not None and free >= floor * fleet_disk.GB:
            return []  # there is room again; the next step removes the file
    elif CAP_REFUSAL.fullmatch(said):
        if fleet_disk.refusal(look.root) is None:
            return []
    else:
        said = "launch refused; run `fleet.py du`"
    return [Item("launch-refused", None, mtime(path), said)]


def question_items(look: Look) -> list[Item]:
    """The open questions, each with its fixed number."""
    return [Item(f"ask:{int(q['n'])}", None, dt.datetime.fromisoformat(q["at"]).timestamp(), decisions.shown(q))
            for q in decisions.open_questions(look.root)]


def asking(root: Path) -> set:
    """Who has an open question; a record that does not read is reported by its own source."""
    try:
        return {q["by"] for q in decisions.open_questions(root)}
    except decisions.Damaged:
        return set()


def replies(root: Path, open_asked: bool) -> list[str]:
    """How to reply, and the answers of the last day, so the owner can object to one."""
    how = [f'Reply with numbers and letters, such as "3 a": to the orchestrator, or fleet.py answer "3 a". {decisions.NOTHING_ELSE}']
    try:
        answered = decisions.recent_answers(root)[-MOST_ANSWERED:]
    except decisions.Damaged:
        answered = []  # said above, by the questions' own source
    return (how if open_asked else []) + answered


def on_owner(context: Path, name: str) -> str:
    said = saved_in(context.read_text(errors="replace")) if context.exists() else None
    why = decisions.clean(said.reason, LONGEST_REASON) if said else ""
    return f"{name}: waits on you, no question asked: {why or 'reason not saved'}"


def gate_items(look: Look) -> list[Item]:
    """What a saved status says only the owner can move: a refused gate, or a wait that names them."""
    items, asked = [], asking(look.root)
    for name, agent in look.awake.items():
        try:
            head, _, gate = agent_saved(look.root, agent).partition(":")
            context = repo_dir(look.root, agent) / ".sdlc" / "context.md"
            if (head, gate) == ("waiting", "owner") and name not in asked:
                items.append(Item(f"owner:{name}", name, mtime(context), on_owner(context, name)))
            if head != "blocked" or gate.strip() not in gates.ACTIONS:
                continue
            ask = f"{name}: blocked at the {gate.strip()} gate; allow it? {attach((row_for(look, name) or {}).get('sessionId'))}"
            items.append(Item(f"gate:{name}:{gate.strip()}", name, mtime(context), ask))
        except Exception as error:  # noqa: BLE001 - one unreadable agent must not hide the others
            look.broken.append(unreadable(name, error))
            look.unsure.extend((f"gate:{name}:", f"owner:{name}"))
    return items


def held_items(look: Look) -> list[Item]:
    """What the fleet did not do by itself because the launch or wake gate is ask; each line only while that is still so."""
    held, chosen = fleet_wakes.held_back(look.root), gates.current_of(look.fleet)
    items = []
    for name in held.get("launch", []) if chosen["launch"] != "auto" else []:
        if not_started(look, name) and not live_rows(look.rows, look.root, name) and not just_started(look.root, name, look.rows):
            items.append(Item(f"held:launch:{name}", name, None, f"{name}: not started, the launch gate is ask; `{fleet_wakes.command_of('launch', name)}`"))
    for name, keys in (held.get("wake", {}) if chosen["wake"] != "auto" else {}).items():
        row = row_for(look, name)
        working = bool(row) and alive(row) and row.get("status") in ("busy", "waiting")
        read = bool(keys) and all(k.startswith("unread:") for k in keys) and not fleet_wakes.unread_key(look.root, name)
        if (name in look.awake or name == bus.ORCHESTRATOR) and not working and not read:
            items.append(Item(f"held:wake:{name}", name, None, f"{name}: not woken, the wake gate is ask; `{fleet_wakes.command_of('wake', name)}`"))
    return items


def stall_items(look: Look) -> list[Item]:
    """What the watcher told the owner, unless the listing now says otherwise. The reason inside a key is never shown."""
    folder = look.root / bus.ORCHESTRATOR
    path = folder / "stalls.json"
    stalls = json.loads(path.read_text()) if path.exists() else {}
    stuck_at = _load(folder / "stuck_told.json", {})
    items = []
    for name, key in sorted(stalls.items()):
        stuck = key.startswith("stuck:")
        sid = key.split(":", 1)[1] if stuck else key.split(":", 1)[0]
        row = next((r for r in look.rows if r.get("sessionId") == sid), None)
        expected = "busy" if stuck else "waiting"
        contradicted = look.rows and (row or {}).get("status") != expected  # an empty listing may be a failed one
        if name not in (*look.awake, bus.ORCHESTRATOR) or contradicted:
            continue
        if stuck:
            items.append(Item(key, name, stuck_at.get(key), f"{name}: busy with no output; `fleet.py wake {name} --force-restart --run`"))
        else:
            at = quiet_since(look, row) if row else None
            items.append(Item(f"stall:{name}:{sid}", name, at, f"{name}: waiting for your input; {attach(sid)}"))
    return items


def session_items(look: Look) -> list[Item]:
    """A turn that ended waiting. `state` is known from documentation only: any other value, or none, adds nothing."""
    items = []
    for name in [*look.awake, bus.ORCHESTRATOR]:
        try:
            row = row_for(look, name)
            if not row or row.get("status") != "idle" or row.get("state") != "blocked":
                continue
            if name in look.awake and agent_saved(look.root, look.awake[name]) not in ("in-progress", "not-started"):
                continue  # its saved status already says what it waits for
            sid = row.get("sessionId")
            items.append(Item(f"session:{name}:{sid}", name, quiet_since(look, row), f"{name}: ended its turn waiting; {attach(sid)}"))
        except Exception as error:  # noqa: BLE001 - one unreadable agent must not hide the others
            look.broken.append(unreadable(name, error))
            look.unsure.append(f"session:{name}:")
    return items


SOURCES = (("questions", question_items, ("ask:",)), ("untrusted folders", untrusted_items, ("untrusted:",)), ("the launch refusal", refused_items, ("launch-refused",)),
           ("saved statuses", gate_items, ("gate:", "owner:")),
           ("held starts and wakes", held_items, ("held:",)), ("stalls", stall_items, ("stall:", "stuck:")), ("sessions", session_items, ("session:",)))


def gather(look: Look) -> list[Item]:
    items, named = [], set()
    for label, source, keys in SOURCES:
        try:
            found = source(look)
        except (Exception, SystemExit) as error:  # noqa: BLE001 - one unreadable source must not hide the others
            look.broken.append(unreadable(label, error))
            look.unsure.extend(keys)
            continue
        for item in found:
            if item.agent not in named:
                items.append(item)
                named.update([item.agent] if item.agent else [])
    return items


def waiting(root: Path, fleet: dict, now: float, seen: dict) -> tuple[list[str], dict]:
    """The section's lines, and the time of each for the next page: the sources are rewritten while nothing changes, so
    a line keeps the earliest time any page gave it."""
    listing = listing_or_none()
    rows = [r for r in listing if isinstance(r, dict)] if isinstance(listing, list) else []
    gone = parked(root)  # a paused or retired agent waits because the owner said so
    look = Look(root, fleet, now, isinstance(listing, list), rows, {a["name"]: a for a in fleet["agents"] if a["name"] not in gone}, [], [])
    items = gather(look)
    since = {i.key: min((t for t in (seen.get(i.key), i.at) if isinstance(t, (int, float))), default=now) for i in items}
    broken = capped(sorted(set(look.broken)), 2) + ([] if look.listed else ["sessions could not be listed"])
    ordered = sorted(items, key=lambda i: since[i.key])
    lines = capped([f"- {stamp(since[i.key])} · {i.text}" for i in ordered], MOST_WAITING - len(broken))  # the page fits a phone
    # what could not be read once must not restart its clocks
    kept = {**{k: t for k, t in seen.items() if k.startswith(tuple(look.unsure))}, **since}
    return (lines + broken or ["Nothing."]) + replies(root, any(i.key.startswith("ask:") for i in items)), kept
