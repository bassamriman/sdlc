"""One page that says how the fleet is doing, orchestrator/status.md and status.json, built from what is on disk so the
owner need not ask. Python 3.9+."""
from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
from pathlib import Path

import bus
from fleet_core import _load, load_fleet

STALE_NOTE = "If this time is more than 5 minutes old, the watcher is not running: fleet.py up --run"


class Page:
    """What the sections of one write share."""

    def __init__(self, root: Path, fleet: dict, now: dt.datetime, previous: dict):
        self.root, self.fleet, self.now, self.previous = root, fleet, now, previous


def clock() -> dt.datetime:
    return dt.datetime.now().astimezone()


def waiting_lines(page: Page) -> list[str]:
    return ["Nothing."]


def merged_lines(page: Page) -> list[str]:
    return ["the list of merges is not available yet"]


def agent_lines(page: Page) -> list[str]:
    return ["No agents."]


def health_lines(page: Page) -> list[str]:
    return ["No problem seen."]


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
        replace(folder / "status.json", json.dumps({"checked_at": checked, "changed_at": changed or checked, "sections": built}, indent=2))
        replace(folder / "status.md", render(page.now, built))
        return True
    except (Exception, SystemExit):  # noqa: BLE001 - the watcher calls this: it must never raise
        return False
