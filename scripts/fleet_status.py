"""One page that says how the fleet is doing, orchestrator/status.md and status.json, built from what is on disk so the
owner need not ask. Python 3.9+."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import tempfile
from pathlib import Path

import bus
import gates
import trust
from fleet_core import (
    AGENT_NAME,
    PR_URL,
    _load,
    load_fleet,
    parked,
    repo_dir,
    sessions_file,
)
from fleet_refusals import refusal_file
from fleet_sessions import listing_or_none, quiet_seconds, session_name
from fleet_state import agent_saved

STALE_NOTE = "If this time is more than 5 minutes old, the watcher is not running: fleet.py up --run"
SHORT_ID = re.compile(r"[\w-]+")
MOST_WAITING = 12
MOST_MERGED = 10


class Page:
    """What the sections of one write share."""

    def __init__(self, root: Path, fleet: dict, now: dt.datetime, previous: dict):
        self.root, self.fleet, self.now, self.previous = root, fleet, now, previous
        found = previous.get("since")
        self.seen = found if isinstance(found, dict) else {}
        self.since: dict = {}


def clock() -> dt.datetime:
    return dt.datetime.now().astimezone()


def agent_lines(page: Page) -> list[str]:
    return ["No agents."]


def health_lines(page: Page) -> list[str]:
    return ["No problem seen."]


def stamp(at: float) -> str:
    return dt.datetime.fromtimestamp(at).astimezone().strftime("%Y-%m-%d %H:%M %Z")


def mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def waiting_agents(page: Page) -> list[dict]:
    """A paused or retired agent waits because the owner said so."""
    gone = parked(page.root)
    return [a for a in page.fleet["agents"] if a["name"] not in gone]


def row_for(page: Page, name: str, rows: list[dict]) -> dict | None:
    """The agent's row, by its recorded session id, else by its fleet name; read only, so nothing is recorded here."""
    sid = _load(sessions_file(page.root), {}).get(name)
    found = [r for r in rows if sid and r.get("sessionId") == sid] or [r for r in rows if r.get("name") == session_name(page.root, name)]
    return max(found, key=lambda r: r.get("startedAt") or 0, default=None)


def attach(sid: object) -> str:
    short = str(sid or "")[:8]
    return f"`claude attach {short}`" if SHORT_ID.fullmatch(short) else "open it in `claude agents`"


def untrusted_items(page: Page, rows: list[dict], covered: set) -> list[tuple]:
    path = page.root / bus.ORCHESTRATOR / "untrusted.json"
    folders = json.loads(path.read_text()) if path.exists() else []
    if not folders:
        return []
    names = ", ".join(a["name"] for a in page.fleet["agents"] if trust.trust_key(repo_dir(page.root, a)) in folders)
    who = names or f"{len(folders)} folder(s)"
    return [(f"untrusted:{who}", mtime(path), f"{who}: untrusted folder; run `fleet.py trust --run` in your own terminal")]


def refused_items(page: Page, rows: list[dict], covered: set) -> list[tuple]:
    """The plugin's own one-line refusal, which names what to run."""
    path = refusal_file(page.root)
    if not path.exists():
        return []
    return [("launch-refused", mtime(path), next(iter(path.read_text().splitlines()), "launch refused")[:240])]


def gate_items(page: Page, rows: list[dict], covered: set) -> list[tuple]:
    items = []
    for agent in waiting_agents(page):
        head, _, gate = agent_saved(page.root, agent).partition(":")
        name, gate = agent["name"], gate.strip()
        if head != "blocked" or gate not in gates.ACTIONS:
            continue
        covered.add(name)
        row = row_for(page, name, rows)
        saved_at = mtime(repo_dir(page.root, agent) / ".sdlc" / "context.md")
        items.append((f"gate:{name}:{gate}", saved_at, f"{name}: blocked at the {gate} gate; allow it? {attach((row or {}).get('sessionId'))}"))
    return items


def stall_items(page: Page, rows: list[dict], covered: set) -> list[tuple]:
    """What the watcher already told the owner once. The reason inside the key is never shown."""
    folder = page.root / bus.ORCHESTRATOR
    path = folder / "stalls.json"
    stalls = json.loads(path.read_text()) if path.exists() else {}
    stuck_at = _load(folder / "stuck_told.json", {})
    known = {*(a["name"] for a in waiting_agents(page)), bus.ORCHESTRATOR}
    items = []
    for name, key in sorted(stalls.items()):
        if name not in known or name in covered:
            continue
        covered.add(name)
        if key.startswith("stuck:"):
            items.append((key, stuck_at.get(key), f"{name}: busy with no output; `fleet.py wake {name} --force-restart --run`"))
            continue
        sid = key.split(":", 1)[0]
        row = next((r for r in rows if r.get("sessionId") == sid), None)
        quiet = quiet_seconds(row) if row else None
        at = None if quiet is None else page.now.timestamp() - quiet
        items.append((f"stall:{name}:{sid}", at, f"{name}: waiting for your input; {attach(sid)}"))
    return items


def session_items(page: Page, rows: list[dict], covered: set) -> list[tuple]:
    """A turn that ended waiting. `state` is known from documentation only: any other value, or none, adds nothing."""
    saved = {a["name"]: a for a in waiting_agents(page)}
    items = []
    for name in [*saved, bus.ORCHESTRATOR]:
        row = row_for(page, name, rows)
        if name in covered or not row or row.get("status") != "idle" or row.get("state") != "blocked":
            continue
        if name in saved and agent_saved(page.root, saved[name]) not in ("in-progress", "not-started"):
            continue  # its saved status already says what it waits for
        quiet = quiet_seconds(row)
        at = None if quiet is None else page.now.timestamp() - quiet
        items.append((f"session:{name}:{row.get('sessionId')}", at, f"{name}: ended its turn waiting; {attach(row.get('sessionId'))}"))
    return items


def first_seen(page: Page, key: str, at: float | None) -> float:
    """Sources are rewritten while nothing changes, so a line keeps the earliest time any page gave it."""
    times = [t for t in (page.seen.get(key), at) if isinstance(t, (int, float))]
    return min(times, default=page.now.timestamp())


def capped(lines: list[str], most: int) -> list[str]:
    return lines if len(lines) <= most else [*lines[:most], f"and {len(lines) - most} more"]


def waiting_lines(page: Page) -> list[str]:
    listing = listing_or_none()
    rows = [r for r in listing if isinstance(r, dict)] if isinstance(listing, list) else []
    items, broken, covered = [], [], set()
    for label, source in (("untrusted folders", untrusted_items), ("the launch refusal", refused_items), ("saved gates", gate_items),
                          ("stalls", stall_items), ("sessions", session_items)):
        try:
            items += source(page, rows, covered)
        except (Exception, SystemExit) as error:  # noqa: BLE001 - one unreadable source must not hide the others
            broken.append(f"{label} could not be read ({type(error).__name__})")
    page.since = {key: first_seen(page, key, at) for key, at, _ in items}
    ordered = sorted(items, key=lambda item: page.since[item[0]])
    lines = capped([f"- {stamp(page.since[key])} · {text}" for key, _, text in ordered], MOST_WAITING)
    if not isinstance(listing, list):
        broken.append("sessions could not be listed")
    return lines + broken or ["Nothing."]


def merge_rows(page: Page) -> list[dict] | None:
    """None when there is no list to read: that is not the same as nothing merged."""
    try:
        import merges  # here: the page is still written where this module is missing
    except ImportError:
        return None
    return merges.recent(page.root, hours=24) if merges.ledger(page.root).exists() else None


def merged_lines(page: Page) -> list[str]:
    rows = merge_rows(page)
    if rows is None:
        return ["the list of merges is not available yet"]
    lines = []
    if rows:
        import merges
    for row in rows:
        at = merges.moment(row["merged_at"]).timestamp()
        agent = str(row["agent"]) if AGENT_NAME.fullmatch(str(row["agent"] or "")) else "no agent"
        lines.append(f"- #{int(row['number'])} · {agent} · {stamp(at)} · {link(row['url']) or 'no link'}")
    return capped(lines, MOST_MERGED) or ["Nothing."]


def link(url: object) -> str | None:
    """Only a pull request URL is shown: a saved field may hold any text."""
    return url if isinstance(url, str) and PR_URL.fullmatch(url) else None


def sections() -> tuple:
    return (("waiting", "Waits on you", waiting_lines), ("merged", "Merged in the last 24 hours", merged_lines),
            ("agents", "Who does what", agent_lines), ("health", "Health", health_lines))


def section(build, page: Page) -> list[str]:
    try:
        return build(page)
    except (Exception, SystemExit) as error:  # noqa: BLE001 - one broken section must not cost the page; only the kind is shown
        return [f"could not be read ({type(error).__name__})"]


def replace(path: Path, text: str) -> None:
    """Through a temporary file of its own, so a reader never sees half a page and two writers never share one."""
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def render(now: dt.datetime, built: dict) -> str:
    blocks = [f"Checked at {now.strftime('%Y-%m-%d %H:%M:%S %Z')}\n{STALE_NOTE}"]
    blocks += ["\n".join([f"## {title}", *built[key]]) for key, title, _ in sections()]
    return "\n\n".join(blocks) + "\n"


def write(root: Path) -> bool:
    """Build both files; False when it could not. Never raises: the watcher calls this after every tick."""
    try:
        fleet = load_fleet(root)
        folder = root / bus.ORCHESTRATOR
        folder.mkdir(exist_ok=True)
        found = _load(folder / "status.json", {})
        previous = found if isinstance(found, dict) else {}
        page = Page(root, fleet, clock(), previous)
        built = {key: section(build, page) for key, _, build in sections()}
        checked = page.now.isoformat()
        changed = previous.get("changed_at") if previous.get("sections") == built else None
        replace(folder / "status.json", json.dumps({"checked_at": checked, "changed_at": changed or checked, "sections": built, "since": page.since}, indent=2))
        replace(folder / "status.md", render(page.now, built))
        return True
    except (Exception, SystemExit):  # noqa: BLE001 - the watcher calls this: it must never raise
        return False
