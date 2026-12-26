"""Cleanup that runs itself: a done agent's worktree goes once its PR is merged (its branch stays in the store), the epic's
end also drops the shared installs and caches, and a sweep lists stale clones without touching them. Uncommitted or unlanded
work is always kept and said."""
from __future__ import annotations

import datetime as dt
import os
import shutil
import time
from pathlib import Path

import bus
import fleet_wakes
import gates
from fleet_clean import CLEAN_DEFAULT, clean_clone, human
from fleet_core import (
    _load,
    _store,
    held,
    load_fleet,
    read_status,
    reaped_file,
    repo_dir,
    retired,
)
from fleet_deps import unused_keys
from fleet_disk import allocated, log_freed, log_usage, shared_copies
from fleet_sessions import listing_or_none, row_of, session_id, session_state
from fleet_single import OUTSIDE
from fleet_state import saved_status
from fleet_store import NotRemoved, is_worktree, remove_workspace, run_git, unpushed
from fleet_waves import pr_merged

UNLISTED = "sessions could not be listed"
WOKEN_GRACE = 300  # a resumed session is not listed for a moment
CARRIED = (".sdlc", ".claude")


def clear_links(old: Path, new: Path, rel: Path) -> None:
    """Archiving again writes here, never through a link an earlier pass left: unlink each link at, above or under new/rel
    that the copy would write to."""
    for part in [*reversed(list(rel.parents)[:-1]), rel]:
        if (new / part).is_symlink():
            (new / part).unlink()
    if (old / rel).is_dir() and not (old / rel).is_symlink():
        for link in [p for p in (new / rel).rglob("*") if p.is_symlink()]:
            source = old / link.relative_to(new)
            if source.exists() or source.is_symlink():
                link.unlink()


def carry(old: Path, new: Path, skip: set | frozenset = frozenset(CLEAN_DEFAULT)) -> None:
    """Ignored files a checkout cannot bring back (env files, saved state), skipping what is rebuilt."""
    listed = run_git(old, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory").stdout.split("\0")
    wanted = {p.rstrip("/") for p in listed if p} | {c for c in CARRIED if (old / c).exists() and c not in skip}
    for rel in sorted(wanted):
        source, target = old / rel, new / rel
        if set(Path(rel).parts) & set(skip) or not source.exists() and not source.is_symlink():
            continue
        clear_links(old, new, Path(rel))
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir() and not source.is_symlink():
            shutil.copytree(source, target, symlinks=True, dirs_exist_ok=True)
        else:
            shutil.copy2(source, target, follow_symlinks=False)


def woken_lately(root: Path, name: str) -> bool:
    """Read or not: its prompt hook reads the messages as the turn starts, before the listing shows it."""
    entries = _load(fleet_wakes.ledger_file(root, name), {}).values()
    return any(time.time() - e.get("at", 0) < WOKEN_GRACE for e in entries)


def keep_reason(root: Path, fleet: dict, agent: dict) -> str | None:
    """Why this done agent's workspace stays; None when removing it loses nothing."""
    repo = repo_dir(root, agent)
    pr = read_status(root, agent)["pr"]
    if woken_lately(root, agent["name"]):
        return "it was woken a moment ago and may be at work in it"
    if pr and pr_merged(repo, pr) is not True:
        return f"the merge of {pr} is not confirmed"
    lost = unpushed(repo, fleet.get("base", "main"))
    return f"unpushed work: {'; '.join(lost[:3])}" if lost else None


def said_done_at(repo: Path) -> float | None:
    """When the agent saved done; None when that is in doubt: no saved context, or a time later than now."""
    try:
        written = (repo / ".sdlc" / "context.md").stat().st_mtime
    except OSError:
        return None
    return written if written <= time.time() else None


def only_announced(message: dict, done_at: float | None) -> bool:
    """Sent to everyone after the agent was done: it asks nothing of a finished session."""
    if message["to"] != "all" or done_at is None:
        return False
    try:
        return dt.datetime.fromisoformat(message["ts"]).timestamp() > done_at
    except ValueError:
        return False


def holding_message(root: Path, agent: dict) -> dict | None:
    """The newest unread message that keeps a finished agent's folder."""
    done_at = said_done_at(repo_dir(root, agent))
    found = [m for m in bus.pending(root, agent["name"]) if not only_announced(m, done_at)]
    return found[-1] if found else None


def held_line(root: Path, name: str, message: dict) -> str:
    remedy = (f"it is retired and is not woken, so nothing reads it: `fleet.py retire {name} --force --delete-clone --run` "
              f"releases the folder and keeps the message in .sdlc/archive/{name}/unread.md"
              if name in retired(root) else
              f"a finished session does not read on its own: `fleet.py wake {name} --run` lets it read it")
    return f"an unread message from {message['from']} to {message['to']} ({message['ts'][:16]}) keeps its folder, and {remedy}"


def news(root: Path, name: str, message: dict) -> bool:
    """True the first time this message is found to hold the folder; the orchestrator is told then, once."""
    path = root / bus.ORCHESTRATOR / "kept_told.json"
    told = _load(path, {})
    if told.get(name) == message["ts"]:
        return False
    _store(path, {**told, name: message["ts"]})
    bus.send((root, OUTSIDE), bus.ORCHESTRATOR, f"Fleet: {name}: {held_line(root, name, message)}.")
    return True


def stranded(root: Path, fleet: dict) -> list[dict]:
    """Retired agents whose folder has no saved context: no cleanup rule fits them, so they are listed and left."""
    found = []
    for agent in fleet["agents"]:
        repo, name = repo_dir(root, agent), agent["name"]
        if name not in retired(root) or not repo.exists() or (repo / ".sdlc" / "context.md").exists():
            continue
        size = workspace_bytes(repo)
        found.append({"agent": name, "bytes": size, "why": f"retired with no saved context, {human(size)} in {repo}: no cleanup rule "
                      "fits it and nothing removes it; look at it and remove it yourself if you do not need it"})
    return found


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


def keep_mail(root: Path, name: str) -> list[str]:
    """Write every unread message of this agent beside its archive; written whole, so a retry adds nothing twice. A row is
    another session's text, so nothing in it is taken for granted."""
    lines = [f"[{r.get('ts')}] {r.get('from')} -> {r.get('to')}: {r.get('text')}" for r in bus.pending(root, name)]
    if lines:
        archive = root / ".sdlc" / "archive" / name
        archive.mkdir(parents=True, exist_ok=True)
        (archive / "unread.md").write_text("".join(f"{line}\n" for line in lines))
    return lines


def remove(root: Path, agent: dict) -> str:
    """The one way a folder is given up: keep what the fleet still reads (status, PR) before it goes. Only an agent that
    is done is recorded, since the record makes it count as done; returns its status. Whatever cannot be written here
    raises before anything is removed."""
    repo, name = repo_dir(root, agent), agent["name"]
    status = read_status(root, agent)
    archive = root / ".sdlc" / "archive" / name
    archive.mkdir(parents=True, exist_ok=True)
    if (repo / ".sdlc").is_dir():
        shutil.copytree(repo / ".sdlc", archive, dirs_exist_ok=True)
    carry(repo, archive / "ignored", skip={*CLEAN_DEFAULT, ".venv", ".sdlc", ".claude"})  # env files and the like
    keep_mail(root, name)
    remove_workspace(repo)
    if status["status"] == "done":
        _store(reaped_file(root), {**_load(reaped_file(root), {}), name: {"pr": status["pr"]}})  # only what really went
    return status["status"]


def release(root: Path, plan: dict, agent: dict) -> str | None:
    """Give up the folder the way the cleanup does, or clean a kept clone; why it could not."""
    if plan["clone"] != "kept":
        repo, name = Path(plan["clone"]), agent["name"]
        archive = root / ".sdlc" / "archive" / name
        try:
            unread = keep_mail(root, name)
            if repo.exists():
                status, plan["archived_to"] = remove(root, agent), str(archive)  # its saved state and ignored files
            else:
                status = read_status(root, agent)["status"]
        except (NotRemoved, OSError, shutil.Error) as e:
            return str(e)
        if unread:
            plan["unread"], plan["unread_kept_in"] = unread, str(archive / "unread.md")
        if status != "done":
            plan["done"] = f"not recorded as done: the epic waits for it until `fleet.py reset {agent['name']} --run` or it leaves fleet.json"
        if repo.parent.is_dir() and {p.name for p in repo.parent.iterdir()} <= {"BRIEF.md"}:  # an outbox or notes stay
            shutil.rmtree(repo.parent)
    elif os.environ.get("SDLC_AGENT_NAME") != plan["agent"]:  # a self-retiring agent's session is still running; prune cleans its clone later
        clean_clone(repo_dir(root, agent), plan["clean"], run=True)
    return None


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
        return {"removed" if act else "would_remove": [], "kept": [*({"agent": a["name"], "why": UNLISTED} for a in found), *stranded(root, fleet)],
                "freed_bytes": 0, "freed": human(0), "unlisted": UNLISTED}
    if act and found:
        log_usage(root)
    for agent in found:
        if message := holding_message(root, agent):
            if not run or news(root, agent["name"], message):
                kept.append({"agent": agent["name"], "why": held_line(root, agent["name"], message)})
            continue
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
    kept += stranded(root, fleet)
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
