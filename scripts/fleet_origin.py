"""What the origin and GitHub are asked. A step asks before it takes the fleet's lock, so nobody is held up by the network."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import NamedTuple

import bus
from fleet_core import load_fleet, repo_dir, waves
from fleet_state import landed
from fleet_store import fetched

LS_REMOTE_LIMIT = 30  # seconds: a command that never answers would stop the watcher without a word


class Origin(NamedTuple):
    """One step's answers."""
    tip: str | None
    fetched: frozenset  # clones of open PRs whose fetch of the base worked
    landed: frozenset  # agents with an open PR that is on the base now
    marker: str | None  # the recorded tip when the origin was asked


def recorded_tip(root: Path) -> str | None:
    marker = root / bus.ORCHESTRATOR / "base.sha"
    return marker.read_text().strip() if marker.exists() else None


def open_prs(root: Path) -> list[str]:
    return [e["name"] for e in waves(root)["running"] if e["status"] == "pr-open"]


def on_base(root: Path, names: list[str]) -> frozenset:
    return frozenset(n for n in names if landed(root, n))


def ask_origin(root: Path) -> Origin:
    fleet, marker = load_fleet(root), recorded_tip(root)
    by_name = {a["name"]: repo_dir(root, a) for a in fleet["agents"]}
    names = open_prs(root)
    tip = base_sha(root, fleet)  # an origin that does not answer this is not asked again for each open PR
    fresh = frozenset(by_name[n] for n in names if tip and by_name[n].exists() and fetched(by_name[n], fleet.get("base", "main")))
    return Origin(tip, fresh, on_base(root, names), marker)


def base_sha(root: Path, fleet: dict) -> str | None:
    """The base branch's tip as the origin sees it, read from any clone that exists."""
    for agent in fleet["agents"]:
        repo = repo_dir(root, agent)
        if repo.exists():
            try:
                out = subprocess.run(["git", "ls-remote", "origin", fleet.get("base", "main")], cwd=repo, capture_output=True, text=True,
                                     timeout=LS_REMOTE_LIMIT)
            except subprocess.TimeoutExpired:
                return None  # the other clones would ask the same origin and wait as long
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.split()[0]
    return None
