"""What a standing agent has already seen, and the three dedupe layers: the ledger itself, open PRs labelled standing:<name>
that say `Report: <id>`, and another live report with the same target key or fingerprint."""
from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
from dataclasses import asdict
from enum import Enum
from pathlib import Path

from fleet_core import _store
from fleet_standing_sources import Report, SourceError

ATTEMPTS = 2


class State(str, Enum):
    SEEN = "seen"
    TRIAGED = "triaged"
    WORKING = "working"
    PR_OPEN = "pr-open"
    MERGED = "merged"
    CLOSED = "closed"
    PROPOSED = "proposed"


LIVE = {State.SEEN, State.TRIAGED, State.WORKING, State.PR_OPEN, State.PROPOSED}


def load(path: Path) -> dict:
    """An unreadable ledger is refused: treating it as empty would triage everything again."""
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        raise SourceError(f"the ledger {path} cannot be read; repair or move it")


def save(path: Path, entries: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _store(path, entries)


def open_reports(repo: str, name: str) -> set:
    """Report ids of this agent's open PRs. A gh failure stops the poll: without it a report could get a second PR."""
    local = Path(repo).expanduser().is_dir()
    where = [] if local else ["--repo", repo]
    command = ["gh", "pr", "list", "--state", "open", "--label", f"standing:{name}", "--limit", "200", "--json", "body", *where]
    try:
        out = subprocess.run(command, cwd=Path(repo).expanduser() if local else None, capture_output=True, text=True, timeout=30)
        rows = json.loads(out.stdout) if out.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        rows = None
    if rows is None:
        raise SourceError("open PRs could not be listed with gh, so nothing is triaged: check gh auth and the repo")
    return {ident for row in rows for ident in re.findall(r"^Report:\s*(\S+)", row.get("body") or "", re.M)}


def twin(entries: dict, report: Report) -> str | None:
    for ident, entry in entries.items():
        same = any(getattr(report, key) and entry.get(key) == getattr(report, key) for key in ("target", "fingerprint"))
        if same and entry["state"] in LIVE:
            return ident
    return None


def add(entries: dict, reports: list, open_ids: set, now: dt.datetime) -> None:
    for report in reports:
        if report.id in entries:
            continue
        original = None if report.id in open_ids else twin(entries, report)
        state = State.PR_OPEN if report.id in open_ids else State.CLOSED if original else State.SEEN
        entries[report.id] = {**asdict(report), "state": state.value, "first_seen": now.isoformat(),
                              **({"duplicate_of": original} if original else {})}


def waiting(entries: dict, batch: int, per_day: int, now: dt.datetime) -> list:
    """The next ids to triage: unclaimed, not given up on, and within what is left of today's allowance."""
    today = now.date().isoformat()
    used = sum(e.get("claimed", "").startswith(today) for e in entries.values())
    free = [i for i, e in entries.items() if e["state"] == State.SEEN and not e.get("batch") and e.get("attempts", 0) < ATTEMPTS]
    return free[:max(0, min(batch, per_day - used))]


def claim(entries: dict, ids: list, batch_id: str, now: dt.datetime) -> None:
    for ident in ids:
        entries[ident].update(batch=batch_id, claimed=now.isoformat())


def release(entries: dict, ids: list) -> None:
    """A triage that produced nothing: its reports go back, and each is tried at most twice."""
    for ident in ids:
        entry = entries[ident]
        entry.pop("batch", None)
        entry.update(attempts=entry.get("attempts", 0) + 1)
