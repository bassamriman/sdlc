"""Cleanup that runs itself: a done agent's worktree goes once its PR is merged (its branch stays in the store), the epic's
end also drops the shared installs and caches, and a sweep lists stale clones without touching them. Uncommitted or unlanded
work is always kept and said."""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import bus
import gates
from fleet_clean import CLEAN_DEFAULT, human
from fleet_core import _load, _store, held, load_fleet, read_status, reaped_file, repo_dir
from fleet_state import saved_status
from fleet_deps import unused_keys
from fleet_disk import allocated, log_freed, log_usage, shared_copies
from fleet_lifecycle import unpushed
from fleet_migrate import carry
from fleet_sessions import listing_or_none, row_of, session_id, session_state
from fleet_store import NotRemoved, is_worktree, remove_workspace, run_git
from fleet_waves import pr_merged


UNLISTED = "sessions could not be listed"


def keep_reason(root: Path, fleet: dict, agent: dict) -> str | None:
    """Why this done agent's workspace stays; None when removing it loses nothing."""
    repo = repo_dir(root, agent)
    pr = read_status(root, agent)["pr"]
    if bus.unread_count(root, agent["name"]):
        return "it has unread messages"
    if pr and pr_merged(repo, pr) is not True:
        return f"the merge of {pr} is not confirmed"
    lost = unpushed(repo, fleet.get("base", "main"))
    return f"unpushed work: {'; '.join(lost[:3])}" if lost else None


def candidates(root: Path, fleet: dict, listing: list[dict] | None) -> list[dict]:
    """Done agents with a worktree nobody is in (with no listing: nobody can be ruled out, and the caller keeps them all).
    Full clones are left to retire --delete-clone, which is its own gate."""
    gone = held(root) | {os.environ.get("SDLC_AGENT_NAME", "")}
    return [a for a in fleet["agents"] if a["name"] not in gone and is_worktree(repo_dir(root, a))
            and saved_status(repo_dir(root, a)) == "done" and (listing is None or not occupied(root, a["name"], listing))]


def occupied(root: Path, name: str, listing: list[dict]) -> bool:
    """Working, or waiting on a human who may be attached."""
    if session_state(root, name, listing) in ("busy", "stuck"):
        return True
    row = row_of(listing, session_id(root, name, listing))
    return bool(row) and row.get("status") == "waiting"


def workspace_bytes(repo: Path) -> int:
    return allocated(repo, set(), {str(c) for c in shared_copies(repo)})


def remove(root: Path, agent: dict) -> None:
    """Keep what the fleet still reads (status, PR) before the folder goes."""
    repo, name = repo_dir(root, agent), agent["name"]
    pr = read_status(root, agent)["pr"]
    archive = root / ".sdlc" / "archive" / name
    shutil.copytree(repo / ".sdlc", archive, dirs_exist_ok=True)
    carry(repo, archive / "ignored", skip={*CLEAN_DEFAULT, ".venv", ".sdlc", ".claude"})  # env files and the like
    remove_workspace(repo)
    _store(reaped_file(root), {**_load(reaped_file(root), {}), name: {"pr": pr}})  # only what really went is cleaned


def drop_shared(root: Path, *, finished: bool, run: bool) -> int:
    """Unused installs after any cleanup; at the epic's end every install and cache."""
    paths = [root / ".sdlc" / "deps", root / ".sdlc" / "cache"] if finished else unused_keys(root)
    size = sum(allocated(p, set()) for p in paths if p.is_dir())
    if run:
        for path in paths:
            shutil.rmtree(path, ignore_errors=True)
    return size


def reap(root: Path, *, run: bool, finished: bool) -> dict:
    fleet = load_fleet(root)
    act = run and gates.parse(gates.encode(fleet))["cleanup"] == "auto"
    removed, kept, freed = [], [], 0
    listing = listing_or_none()
    found = candidates(root, fleet, listing)
    if listing is None:  # anyone may be at work: keep every workspace and shared install
        return {"removed" if act else "would_remove": [], "kept": [{"agent": a["name"], "why": UNLISTED} for a in found],
                "freed_bytes": 0, "freed": human(0), "unlisted": UNLISTED}
    if act and found:
        log_usage(root)
    for agent in found:
        reason = keep_reason(root, fleet, agent)
        if reason:
            kept.append({"agent": agent["name"], "why": reason})
            continue
        size = workspace_bytes(repo_dir(root, agent))
        if act:
            try:
                remove(root, agent)
            except (NotRemoved, OSError, shutil.Error) as e:  # one workspace that cannot go must not end the pass
                kept.append({"agent": agent["name"], "why": str(e)})
                continue
            log_freed(root, agent["name"], size, "worktree")
        removed.append({"agent": agent["name"], "freed_bytes": size})
        freed += size
    shared = drop_shared(root, finished=finished, run=act) if finished or removed else 0
    if act and shared:
        log_freed(root, None, shared, "shared")
    total = freed + shared
    return {"removed" if act else "would_remove": removed, "kept": kept, "freed_bytes": total, "freed": human(total)}


def activity_files(repo: Path) -> list[Path]:
    """What moves when anyone works in a clone."""
    git_dir = Path(run_git(repo, "rev-parse", "--path-format=absolute", "--git-dir").stdout.strip() or repo / ".git")
    found = [repo, git_dir / "HEAD", git_dir / "index", git_dir / "logs" / "HEAD", repo / ".sdlc" / "context.md", repo / ".sdlc" / "state.json"]
    return [p for p in found if p.exists()]


def idle_days(repo: Path) -> float:
    return (time.time() - max(p.stat().st_mtime for p in activity_files(repo))) / 86400


def sweep(parent: Path, *, days: int) -> list[dict]:
    """Clones of any fleet under parent, untouched for more than days and holding no unpushed work. Lists; never deletes."""
    found = []
    for definition in sorted(parent.glob("*/.sdlc/fleet.json")):
        root = definition.parents[1]
        fleet = _load(definition, {})
        for agent in fleet.get("agents", []):
            repo = repo_dir(root, agent)
            if not (repo / ".git").exists():
                continue
            age = idle_days(repo)  # read before git status, which rewrites the index
            if age > days and not unpushed(repo, fleet.get("base", "main")):
                size = workspace_bytes(repo)
                found.append({"fleet": str(root), "agent": agent["name"], "path": str(repo), "idle_days": int(age), "size": human(size), "bytes": size})
    return found
