"""Log each merged fleet PR once, with how long it was open as GitHub reports it."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import NamedTuple

import record
from fleet_core import _load, _store, gh_out, load_fleet, read_status, repo_dir


class Merge(NamedTuple):
    epic: str
    agent: str
    repo: Path
    url: str


def ledger(root: Path) -> Path:
    return root / "orchestrator" / "merges.json"


def minutes_open(answer: dict) -> float:
    moment = lambda key: dt.datetime.fromisoformat(answer[key].replace("Z", "+00:00"))
    return round((moment("mergedAt") - moment("createdAt")).total_seconds() / 60, 1)


def seen(root: Path, merge: Merge) -> None:
    """A PR GitHub does not call MERGED, or a gh failure, leaves the ledger alone so a later step asks again."""
    logged = _load(ledger(root), [])
    if merge.url in logged or not record.enabled():
        return
    try:
        answer = json.loads(gh_out(merge.repo, "pr", "view", merge.url, "--json", "state,createdAt,mergedAt"))
        if answer.get("state") != "MERGED":
            return
        record.append({"kind": "merge", "cwd": merge.repo.name, "agent": merge.agent, "epic": merge.epic, "url": merge.url,
                       "merged_at": answer["mergedAt"], "minutes": minutes_open(answer)})
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        return
    _store(ledger(root), [*logged, merge.url])


def sweep(root: Path, done: list[str]) -> None:
    """Every done agent with a PR: whether it saved done itself or GitHub told the fleet, this is where the merge is seen."""
    fleet = load_fleet(root)
    for agent in (a for a in fleet["agents"] if a["name"] in done):
        url, repo = read_status(root, agent)["pr"], repo_dir(root, agent)
        if url and repo.exists():
            seen(root, Merge(fleet["name"], agent["name"], repo, url))
