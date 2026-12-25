"""One-time conversion of a fleet's full clones into worktrees of one store. A clone with anything that could be lost
(uncommitted files, a stash, unpushed commits, its own worktrees or submodules, a live session) is left as it is."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import trust
from fleet_clean import CLEAN_DEFAULT, human
from fleet_core import load_fleet, repo_dir
from fleet_deps import provide_all, specs_for
from fleet_disk import allocated, log_freed
from fleet_launch import write_settings
from fleet_lifecycle import unpushed
from fleet_sessions import listing_or_none, session_state
from state import exclude_file
from fleet_store import add_worktree, ensure_store, remove_workspace, run_git, store_dir

CARRIED = (".sdlc", ".claude")


def blocker(root: Path, fleet: dict, agent: dict) -> str | None:
    repo, name = repo_dir(root, agent), agent["name"]
    listing = listing_or_none()
    if listing is None:
        return "sessions could not be listed"
    if name == os.environ.get("SDLC_AGENT_NAME") or session_state(root, name, listing) not in ("stopped", "absent"):
        return "its session is alive; stop it first (claude stop) and migrate again"
    if (repo / ".gitmodules").exists() or run_git(repo, "worktree", "list", "--porcelain").stdout.count("worktree ") > 1:
        return "it has submodules or worktrees of its own"
    if any(p.suffix != ".sample" for p in (repo / ".git" / "hooks").glob("*")):
        return "it has git hooks of its own"
    if run_git(repo, "stash", "list").stdout.strip():
        return "it has a stash"
    lost = unpushed(repo, fleet.get("base", "main"))
    return f"unpushed work: {'; '.join(lost[:3])}" if lost else None


def saved_bytes(root: Path, fleet: dict, agent: dict) -> int:
    """What conversion frees: this clone's own history, and the installs that become copy-on-write."""
    repo = repo_dir(root, agent)
    shared = [repo / Path(s["lockfile"]).parent / s["dir"] for s in specs_for(fleet, repo) if s.get("shared")]
    return allocated(repo / ".git", set()) + sum(allocated(d, set()) for d in shared if d.is_dir())


def take_branches(store: Path, repo: Path) -> bool:
    """Every local branch, tag and note moves to the store; one the store holds at a diverged commit stops the conversion."""
    listed = run_git(repo, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads", "refs/tags", "refs/notes").stdout
    for tip, name in (line.split(" ", 1) for line in listed.splitlines()):
        held_already = run_git(store, "merge-base", "--is-ancestor", tip, name).returncode == 0  # the store is at or past it
        if not held_already and run_git(store, "fetch", "-q", str(repo), f"{name}:{name}").returncode != 0:
            return False
    return True


def take_remotes(store: Path, repo: Path) -> None:
    have = run_git(store, "remote").stdout.split()
    for name in run_git(repo, "remote").stdout.split():
        if name not in have:
            run_git(store, "remote", "add", name, run_git(repo, "remote", "get-url", name).stdout.strip())


def take_excludes(store: Path, repo: Path) -> None:
    """Patterns only this clone ignored stay ignored, so carried env files never become something to commit."""
    mine, theirs = exclude_file(repo), exclude_file(store)
    if not mine.is_file():
        return
    have = theirs.read_text().splitlines() if theirs.is_file() else []
    added = [line for line in mine.read_text().splitlines() if line and not line.startswith("#") and line not in have]
    theirs.parent.mkdir(parents=True, exist_ok=True)
    theirs.write_text("\n".join(have + added) + "\n")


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


def carry(old: Path, new: Path, skip: set = frozenset(CLEAN_DEFAULT)) -> None:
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


def convert(root: Path, fleet: dict, agent: dict) -> str | None:
    """None on success, else why the clone was left (or put back) as it was."""
    repo, base = repo_dir(root, agent), fleet.get("base", "main")
    branch = run_git(repo, "branch", "--show-current").stdout.strip()
    if not branch:
        return "its HEAD is detached"
    store = ensure_store(root, agent)
    take_remotes(store, repo)
    take_excludes(store, repo)
    if not take_branches(store, repo):
        return "a branch of the same name differs in the store"
    old = repo.with_name(repo.name + ".premigration")
    if old.exists():
        return f"{old.name} is left over from an earlier conversion; move it away first"
    repo.rename(old)
    try:
        if not add_worktree(store, repo, branch, base):
            raise OSError(f"could not add a worktree on {branch}")
        carry(old, repo)
    except (OSError, shutil.Error) as e:
        if repo.exists():
            run_git(store, "worktree", "remove", "--force", str(repo))
            shutil.rmtree(repo, ignore_errors=True)
        old.rename(repo)
        return str(e)
    shutil.rmtree(old)
    write_settings(root, agent, fleet)
    trust.mark_new(root, fleet, repo)  # the store is new to Claude Code; a fleet the owner trusted stays trusted
    provide_all(root, repo)
    return None


def migrate(root: Path, *, run: bool) -> dict:
    fleet = load_fleet(root)
    done, skipped, freed, stores = [], [], 0, set()
    for agent in fleet["agents"]:
        repo = repo_dir(root, agent)
        old = repo.with_name(repo.name + ".premigration")
        if run and old.is_dir() and not repo.exists():
            old.rename(repo)  # an interrupted conversion: put the clone back, then judge it again
        if old.is_dir() and (repo / ".git").is_file():
            skipped.append({"agent": agent["name"], "why": f"an interrupted conversion left {old}; compare it with {repo} and remove it"})
        if not (repo / ".git").is_dir():
            continue
        why = blocker(root, fleet, agent)
        size = 0 if why else saved_bytes(root, fleet, agent)
        why = why or (convert(root, fleet, agent) if run else None)
        if why:
            skipped.append({"agent": agent["name"], "why": why})
            continue
        if run:
            log_freed(root, agent["name"], size, "migration")
        done.append({"agent": agent["name"], "frees_bytes": size})
        stores.add(str(store_dir(root, agent)))
        freed += size
    verdict = {"migrated" if run else "would_migrate": done, "skipped": skipped,
               "freed_bytes" if run else "would_free_bytes": freed, "freed" if run else "would_free": human(freed)}
    note = "git config set only in an old clone (identity, hooksPath, credential settings) is not carried over"
    return {**verdict, "note": note, "trust_once": [f"cd {s} && claude" for s in sorted(stores)]} if done else verdict
