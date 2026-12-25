"""Fleet cleanup: rebuildable leftovers in clones, and pruning finished or duplicate sessions."""
from __future__ import annotations

import bus
import shutil
import subprocess
from pathlib import Path

from fleet_core import _load, load_fleet, repo_dir, retired
from fleet_state import agent_saved
from fleet_sessions import STOP_LIMIT, alive, listed_sessions, row_of, session_id, session_name


def wrapped(root: Path) -> set[str]:
    """Agents whose session has nothing left: they saved done themselves and have read every message."""
    return {a["name"] for a in load_fleet(root)["agents"]
            if agent_saved(root, a).startswith("done") and not bus.unread_count(root, a["name"])}


def prune_victims(root: Path, *, finished: bool) -> list[str]:
    """Only the fleet's own leftovers: an idle session carrying a fleet session name (sdlc/<epic>/<agent>) that is not that
    agent's recorded session; with finished, also the real sessions of agents that saved done. A session the human opened (any other name),
    or anything busy, is never touched."""
    names = [a["name"] for a in load_fleet(root)["agents"]] + [bus.ORCHESTRATOR]
    titles = {session_name(root, n): n for n in names}
    real = {n: session_id(root, n) for n in names}  # resolve by name first, so an empty cache never marks live sessions stray
    owner = {sid: n for n, sid in real.items() if sid}
    done = wrapped(root)
    rows = listed_sessions()  # a failed listing is empty, so nothing is pruned
    victims = []
    for row in rows:
        sid, title = row.get("sessionId"), row.get("name", "")
        if not sid or title not in titles or row.get("status") in ("busy", "waiting"):  # a session waiting on a human may have one attached
            continue
        if stray(rows, titles[title], real[titles[title]], row) or (finished and owner.get(sid) in done):
            victims.append(row.get("id") or sid[:8])
    return victims


def stray(rows: list[dict], name: str, real: str | None, row: dict) -> bool:
    """A copy of an agent's real session, judged only when that one is in the same listing: each lookup lists for itself, and a
    failed one falls back to a cached id that may be old. A running copy is never dropped for a real one that is not running."""
    kept = row_of(rows, real)
    return name != bus.ORCHESTRATOR and kept is not None and row["sessionId"] != real and (alive(kept) or not alive(row))


CLEAN_DEFAULT = ["node_modules", "dist", "build", "test-results", "playwright-report", ".pytest_cache", ".ruff_cache", ".mypy_cache", "__pycache__", ".next", ".turbo", ".cache", "coverage"]


def clean_names(root: Path) -> list[str]:
    """The directory names a retired clone loses: fleet.json "clean" when it is a list, else CLEAN_DEFAULT."""
    value = _load(root / ".sdlc" / "fleet.json", {}).get("clean")
    return value if isinstance(value, list) and all(isinstance(v, str) for v in value) else CLEAN_DEFAULT


def tree_bytes(path: Path) -> int:
    total = 0
    for f in [path, *path.rglob("*")]:
        try:
            total += 0 if f.is_dir() and not f.is_symlink() else f.lstat().st_size
        except OSError:
            continue
    return total


def holds_work(repo: Path, path: Path) -> bool:
    """True when the directory has tracked files or untracked files git does not ignore (real work), or when git cannot say."""
    rel = str(path.relative_to(repo))
    for extra in ((), ("--others", "--exclude-standard")):
        done = subprocess.run(["git", "-C", str(repo), "ls-files", *extra, "--", rel], capture_output=True, text=True)
        if done.returncode != 0 or done.stdout.strip():
            return True
    return False


def leftovers(repo: Path, names: list[str]) -> list[Path]:
    """Directories named in the list that hold only ignored files, outermost only. Skipped: .git, nested repos and submodules (a
    .git entry inside), symlinks, and any directory with tracked or unignored files, which is work, not a leftover."""
    found, stack = [], [repo]
    while stack:
        try:
            children = sorted(stack.pop().iterdir())
        except OSError:
            continue
        for child in children:
            if child.is_symlink() or not child.is_dir() or child.name == ".git" or (child / ".git").exists():
                continue
            if child.name in names and not holds_work(repo, child):
                found.append(child)
            else:
                stack.append(child)
    return found


def human(size: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{size} B"
        size /= 1024
    return ""


def clean_clone(repo: Path, names: list[str], *, run: bool) -> dict:
    """Delete (or with run=False only count) a clone's rebuildable leftovers; commits and branches are never touched."""
    found = leftovers(repo, names) if repo.exists() else []
    size = sum(tree_bytes(p) for p in found)
    if run:
        for path in found:
            shutil.rmtree(path, ignore_errors=True)
    return {"freed_bytes": size, "freed": human(size), "removed": [str(p.relative_to(repo)) for p in found]}


def clean_retired(root: Path, *, run: bool) -> list[dict]:
    gone = retired(root)
    agents = [a for a in load_fleet(root)["agents"] if a["name"] in gone]
    rows = [{"agent": a["name"], **clean_clone(repo_dir(root, a), clean_names(root), run=run)} for a in agents]
    return [r for r in rows if r["removed"]]


def remove_session(sid: str) -> bool:
    """Stop and remove one session. False on a timeout: it stays listed, and the next step tries again."""
    try:
        for verb in ("stop", "rm"):
            subprocess.run(["claude", verb, sid], capture_output=True, timeout=STOP_LIMIT, check=False)
    except subprocess.TimeoutExpired:
        return False
    return True


def prune(root: Path, *, finished: bool, run: bool) -> dict:
    """Remove stray copies under the fleet root (sessions that are not the recorded real ones); with finished=True also the real
    sessions of agents that saved done. Also empties the rebuildable leftovers of retired agents' clones, and reports the space freed."""
    victims = prune_victims(root, finished=finished)
    if run:
        victims = [sid for sid in victims if remove_session(sid)]
    return {"pruned" if run else "would_prune": victims, "cleaned" if run else "would_clean": clean_retired(root, run=run)}
