"""Dependencies installed once per lockfile hash and given to each agent as a copy-on-write copy (APFS `cp -c`), declared
per stack pack as "deps": [{"lockfile", "dir", "command", "shared"}]. fleet.json "deps" replaces the list, false turns it off."""
from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import detect
from fleet_core import cache_env, load_fleet, repo_dir
from fleet_sessions import listing_or_none

INSTALL_TIMEOUT = 900


def inside(path: str) -> bool:
    """A relative path that names something below where it starts: what gets removed and rewritten is never outside."""
    parts = Path(path).parts
    return bool(parts) and not Path(path).is_absolute() and ".." not in parts


def specs_for(fleet: dict, repo: Path) -> list[dict]:
    """The installs this workspace needs: one per directory, the first listed lockfile that exists winning."""
    declared = fleet.get("deps")
    declared = detect.best_pack(repo).get("deps", []) if declared is None else declared or []
    chosen = {}
    for spec in declared:
        if inside(spec["lockfile"]) and inside(spec["dir"]) and (repo / spec["lockfile"]).is_file():
            chosen.setdefault(str(Path(spec["lockfile"]).parent / spec["dir"]), spec)
    return list(chosen.values())


def key_of(repo: Path, spec: dict) -> str:
    content = (repo / spec["lockfile"]).read_bytes()
    return hashlib.sha1(b"\0".join([content, spec["command"].encode(), sys.platform.encode()])).hexdigest()[:16]


def clone_copy(source: Path, target: Path) -> bool:
    """A copy that shares blocks until a file changes, where the filesystem can; a plain copy otherwise."""
    how = ["-c"] if sys.platform == "darwin" else ["--reflink=auto"]
    for flags in (how, []):
        if subprocess.run(["cp", *flags, "-R", str(source), str(target)], capture_output=True).returncode == 0:
            return True
        shutil.rmtree(target, ignore_errors=True)
    return False


def replace_with_copy(snapshot: Path, target: Path) -> bool:
    """The old folder goes only once the new one is complete."""
    staging = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    if not clone_copy(snapshot, staging):
        return False
    shutil.rmtree(target, ignore_errors=True)
    staging.replace(target)
    return True


def install(root: Path, lockdir: Path, command: str) -> str | None:
    """None on success, else the last line of what went wrong."""
    env = {**os.environ, **cache_env(root, load_fleet(root))}
    try:
        done = subprocess.run(shlex.split(command), cwd=lockdir, env=env, capture_output=True, text=True, timeout=INSTALL_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        return str(e)
    return None if done.returncode == 0 else ((done.stderr or done.stdout).strip().splitlines() or [f"exit {done.returncode}"])[-1]


def marker(repo: Path, spec: dict) -> Path:
    """Which lockfile key a workspace's dependency folder was made from; kept inside the folder, so it dies with it."""
    return repo / Path(spec["lockfile"]).parent / spec["dir"] / ".sdlc-deps-key"


def provide(root: Path, repo: Path, spec: dict) -> str:
    lockdir = repo / Path(spec["lockfile"]).parent
    target, key = lockdir / spec["dir"], key_of(repo, spec)
    if marker(repo, spec).is_file() and marker(repo, spec).read_text() == key:
        return "present"
    snapshot = root / ".sdlc" / "deps" / key / spec["dir"]
    if spec.get("shared") and snapshot.is_dir():
        return "copied" if replace_with_copy(snapshot, target) else "failed: could not copy the shared install"
    existed = target.exists()
    failed = install(root, lockdir, spec["command"])
    if failed:
        if not existed:
            shutil.rmtree(target, ignore_errors=True)
        return f"failed: {failed}"
    if target.is_dir():
        marker(repo, spec).write_text(key)
        if spec.get("shared"):
            share(target, snapshot)
    return "installed"


def share(target: Path, snapshot: Path) -> None:
    """Publish a fresh install for the next agent; a half copy is never visible under the key."""
    staging = snapshot.with_name(f"{snapshot.name}.{os.getpid()}.tmp")
    staging.parent.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(staging, ignore_errors=True)
    if clone_copy(target, staging):
        try:
            staging.replace(snapshot)
        except OSError:  # another process published this key first
            shutil.rmtree(staging, ignore_errors=True)


def provide_all(root: Path, repo: Path) -> dict:
    return {str(Path(s["lockfile"])): provide(root, repo, s) for s in specs_for(load_fleet(root), repo)}


def unused_keys(root: Path) -> list[Path]:
    """Shared installs no workspace's lockfile asks for any more."""
    fleet, store = load_fleet(root), root / ".sdlc" / "deps"
    repos = [repo_dir(root, a) for a in fleet["agents"]]
    used = {key_of(r, s) for r in repos if r.exists() for s in specs_for(fleet, r)}
    return [p for p in sorted(store.iterdir()) if p.name not in used] if store.is_dir() else []


def sync_deps(root: Path, *, run: bool, busy: frozenset = frozenset()) -> dict:
    """Bring every idle workspace's dependencies to its lockfile, then drop the shared installs nobody uses. With run it
    takes its own look at who is at work, and stops when the sessions cannot be listed."""
    fleet = load_fleet(root)
    if run:
        from fleet_reap import occupied  # here: fleet_reap imports this module

        if (listing := listing_or_none()) is None:
            raise SystemExit("deps: the sessions could not be listed (claude agents), so nobody can be ruled out as at work; nothing was changed")
        busy |= {a["name"] for a in fleet["agents"] if occupied(root, a["name"], listing)}
    repos = {a["name"]: repo_dir(root, a) for a in fleet["agents"] if a["name"] not in busy}
    provided = {n: provide_all(root, r) for n, r in repos.items() if r.exists()} if run else {}
    dropped = unused_keys(root)
    if run:
        for path in dropped:
            shutil.rmtree(path, ignore_errors=True)
    return {"provided": provided, "dropped" if run else "would_drop": [p.name for p in dropped]}
