"""Log each merged fleet PR once, with how long it was open as GitHub reports it."""
from __future__ import annotations

import datetime as dt
import fcntl
import json
from pathlib import Path
from typing import NamedTuple

import record
from fleet_core import PR_URL, _load, _store, gh_out, load_fleet, repo_dir

FINAL = ("MERGED", "CLOSED")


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
    """A final PR is noted once; a MERGED one also gets a row. An open PR or a gh failure is asked about again at a later step.
    The lock keeps the watcher and a scheduled tick from logging one merge twice."""
    if not record.enabled():
        return
    ledger(root).parent.mkdir(exist_ok=True)
    with ledger(root).with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        note(root, merge)


def note(root: Path, merge: Merge) -> None:
    logged = _load(ledger(root), [])
    if merge.url in logged:
        return
    try:
        answer = json.loads(gh_out(merge.repo, "pr", "view", merge.url, "--json", "state,createdAt,mergedAt"))
        if answer.get("state") not in FINAL:
            return
        if answer["state"] == "MERGED":
            record.append({"kind": "merge", "cwd": merge.repo.name, "agent": merge.agent, "epic": merge.epic, "url": merge.url,
                           "merged_at": answer["mergedAt"], "minutes": minutes_open(answer)})
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        return
    _store(ledger(root), [*logged, merge.url])


def saved_pr(repo: Path) -> str | None:
    """The PR the agent recorded, read from its files only: no GitHub call."""
    url = _load(repo / ".sdlc" / "state.json", {}).get("pr_url")
    context = repo / ".sdlc" / "context.md"
    found = None if url or not context.exists() else PR_URL.search(context.read_text())
    return url or (found.group(0) if found else None)


def sweep(root: Path, done: list[str]) -> None:
    """Every done agent with a PR: whether it saved done itself or GitHub told the fleet, this is where the merge is seen."""
    if not record.enabled():
        return
    fleet = load_fleet(root)
    for agent in (a for a in fleet["agents"] if a["name"] in done):
        repo = repo_dir(root, agent)
        if repo.exists() and (url := saved_pr(repo)):
            seen(root, Merge(fleet["name"], agent["name"], repo, url))
