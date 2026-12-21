"""Why a step launched nothing (no disk room, an untrusted folder), said where an unattended fleet will see it."""
from __future__ import annotations

import bus
import sys
from pathlib import Path

import trust
from fleet_core import _load, _store, load_fleet, parked, repo_dir
from fleet_disk import refusal


def refusal_file(root: Path) -> Path:
    """Why the last step launched nothing; present for as long as that episode lasts."""
    return root / bus.ORCHESTRATOR / "launch.refused"


def refused_launch(root: Path, waiting: list[str]) -> str | None:
    """The disk refusal for agents waiting to launch, kept for the step's result and told to the owner once per episode."""
    full = refusal(root) if waiting else None
    marker = refusal_file(root)
    if full is None:
        marker.unlink(missing_ok=True)
        return None
    if not marker.exists():
        from fleet_watch import tell_owner  # here: fleet_watch imports this module
        tell_owner(root, f"{full} (waiting: {', '.join(waiting)})")
    marker.parent.mkdir(exist_ok=True)
    marker.write_text(full)
    print(full, file=sys.stderr)
    return full


def untrusted_agents(root: Path, ready: list[str], *, run: bool) -> dict[str, str]:
    """READY agents Claude Code would refuse, each with the folder to trust; the owner hears about each folder once, since
    nobody reads the watcher's stderr."""
    by_name, skip = {a["name"]: a for a in load_fleet(root)["agents"]}, parked(root)
    repos = {n: repo_dir(root, by_name[n]) for n in ready if n in by_name and n not in skip}
    refused = {n: why for n, repo in repos.items() if (why := trust.refusal(root, repo))}
    folders = {n: trust.trust_key(repos[n]) for n in refused}
    if run:
        tell_untrusted(root, refused, folders)
    return folders


def tell_untrusted(root: Path, refused: dict[str, str], folders: dict[str, str]) -> None:
    from fleet_watch import tell_owner  # fleet_watch imports this module
    path = root / bus.ORCHESTRATOR / "untrusted.json"
    told = _load(path, [])
    for folder in sorted(set(folders.values()) - set(told)):
        names = [n for n in refused if folders[n] == folder]
        tell_owner(root, f"{', '.join(names)} {refused[names[0]]}")
    if folders or told:
        path.parent.mkdir(exist_ok=True)
        _store(path, sorted(set(folders.values())))
