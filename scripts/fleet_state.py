"""What an agent's own folder and GitHub say about it, beside the computed status: its saved line, whether its worktree was
cleaned away, and whether its branch landed."""
from __future__ import annotations

import subprocess
from pathlib import Path

from fleet_core import _load, load_fleet, read_status, reaped_file, repo_dir


PR_VIEW_LIMIT = 30  # seconds: a command that never answers would stop the watcher without a word


FETCH_LIMIT = 60


hung: set[str] = set()  # what hit its limit: not asked again until the next tick, so the limits do not add up per agent


def saved_status(repo: Path) -> str:
    """The agent's own **Status** line, lower-cased, never inferred from GitHub; in-progress when nothing is saved."""
    context = repo / ".sdlc" / "context.md"
    lines = context.read_text().splitlines() if context.exists() else []
    line = next((l for l in lines if l.startswith("**Status**")), "")
    return line.split(":", 1)[-1].strip().lower() or "in-progress"


def is_cleaned(root: Path, name: str) -> bool:
    """The agent's worktree was cleaned away after it finished; nothing can run there until `reset` recreates it."""
    agent = next((a for a in _load(root / ".sdlc" / "fleet.json", {}).get("agents", []) if a["name"] == name), None)
    return bool(agent) and name in _load(reaped_file(root), {}) and not repo_dir(root, agent).exists()


def agent_saved(root: Path, agent: dict) -> str:
    """The agent's own saved status; a cleaned-away agent had saved done."""
    return "done" if is_cleaned(root, agent["name"]) else saved_status(repo_dir(root, agent))


def pr_merged(repo: Path, pr: str | None) -> bool | None:
    """GitHub's answer when it can give one: a squash or rebase merge leaves the branch's commits outside origin/<base>."""
    if not pr or "gh" in hung:
        return None
    try:
        out = subprocess.run(["gh", "pr", "view", pr, "--json", "state", "-q", ".state"], cwd=repo, capture_output=True, text=True, timeout=PR_VIEW_LIMIT)
    except subprocess.TimeoutExpired:
        hung.add("gh")
        return None
    except OSError:
        return None
    return out.stdout.strip() == "MERGED" if out.returncode == 0 and out.stdout.strip() else None


def landed(root: Path, name: str) -> bool:
    """True when the agent's branch is already contained in origin/<base>: its PR merged, so its pr-open status is stale."""
    fleet = load_fleet(root)
    agent = next((a for a in fleet["agents"] if a["name"] == name), None)
    repo = repo_dir(root, agent) if agent else None
    if not agent or not repo or not repo.exists():
        return False
    verdict = pr_merged(repo, read_status(root, agent)["pr"])
    if verdict is not None:
        return verdict
    if "fetch" in hung:
        return False
    try:
        subprocess.run(["git", "fetch", "-q", "origin"], cwd=repo, capture_output=True, timeout=FETCH_LIMIT)
    except subprocess.TimeoutExpired:
        hung.add("fetch")
        return False  # not confirmed; the stale refs are not asked
    return subprocess.run(["git", "merge-base", "--is-ancestor", f"origin/{agent['branch']}", f"origin/{fleet.get('base', 'main')}"],
                          cwd=repo, capture_output=True).returncode == 0
