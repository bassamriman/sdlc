#!/usr/bin/env python3
"""Folder trust, once per fleet. The owner runs `fleet.py trust --run`; from then on the plugin marks each clone it creates the
documented manual way, `projects.<repository>.hasTrustDialogAccepted` in Claude Code's own .claude.json. Nothing else in that file changes."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import bus
import gates
from fleet_core import load_fleet, repo_dir, shared_dir

KEY = "hasTrustDialogAccepted"


def config_file() -> Path:
    home = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(home or Path.home()) / ".claude.json"


def projects() -> dict:
    """Raises ValueError on a file that cannot be read back, so a writer never replaces what it did not understand."""
    file = config_file()
    return json.loads(file.read_text()) if file.exists() else {}


def trust_key(folder: Path) -> str:
    """Claude Code keys trust on the repository; a linked worktree shares its main repository's. A folder that only sits
    inside a repository keys on itself, so marking it never trusts the whole repository."""
    if not (folder / ".git").exists():
        return str(folder.resolve())
    found = subprocess.run(["git", "-C", str(folder), "rev-parse", "--path-format=absolute", "--git-common-dir"], capture_output=True, text=True)
    common = Path((found.stdout or "").strip() or "-")
    return str(common.parent.resolve() if common.name == ".git" else folder.resolve())


def is_trusted(folder: Path) -> bool:
    try:
        return bool(projects().get("projects", {}).get(trust_key(folder), {}).get(KEY))
    except (OSError, ValueError, AttributeError):
        return False


def write_atomically(file: Path, data: dict) -> None:
    file = file.resolve()  # a dotfiles symlink stays a link
    mode = file.stat().st_mode & 0o777 if file.exists() else 0o600
    handle, scratch = tempfile.mkstemp(dir=file.parent, prefix=".claude.json.")
    with os.fdopen(handle, "w") as out:
        json.dump(data, out, indent=2)
    os.chmod(scratch, mode)
    os.replace(scratch, file)


def mark(folders: list[Path]) -> list[str]:
    data = projects()
    entries = data.setdefault("projects", {})
    keys = [trust_key(f) for f in folders]
    for key in keys:
        entries[key] = {**entries.get(key, {}), KEY: True}
    write_atomically(config_file(), data)
    return keys


def marker(root: Path) -> Path:
    """The owner's yes, outside every agent's and the orchestrator's workspace, so no session can write it."""
    return root / ".sdlc" / "trusted.json"


def allowed(fleet: dict) -> bool:
    return gates.parse(gates.encode(fleet))["trust"] != "off"


def mark_new(root: Path, fleet: dict, folder: Path) -> None:
    """A clone the plugin just made, in a fleet the owner trusted."""
    if marker(root).exists() and allowed(fleet):
        try:
            mark([folder])
        except (OSError, ValueError) as error:
            print(f"sdlc: {folder} not marked trusted, {config_file()} could not be updated ({error})", file=sys.stderr)


def refusal(root: Path, repo: Path) -> str | None:
    """Why launching here would die, naming the folder Claude Code looks up (a worktree's store), and the one way out;
    None when it is already trusted."""
    if not (repo / ".git").exists() or is_trusted(repo):
        return None
    folder = trust_key(repo)
    if allowed(load_fleet(root)):
        fix = (f"The owner trusts the whole fleet once, from their own shell: cd {shlex.quote(str(root))} && "
               f"python3 {shlex.quote(str(Path(__file__).with_name('fleet.py')))} trust --run")
    else:
        fix = f"The trust gate is off, so the owner trusts this folder by hand: cd {shlex.quote(folder)} && claude"
    return f"not launched: {folder} is not a trusted folder, and claude --bg refuses one. {fix}"


def fleet_folders(root: Path, fleet: dict) -> list[Path]:
    """Every folder a launch can depend on, the shared stores included, a store with no working copy yet too."""
    clones = [repo_dir(root, a) for a in fleet["agents"]]
    stores = sorted((root / ".sdlc" / "repos").glob("*/"))
    found = [f for f in [*clones, shared_dir(root), *stores] if f.is_dir()]
    return [*found, root / bus.ORCHESTRATOR]  # listed before it exists: the launch that creates it needs it trusted


def keyed(root: Path, fleet: dict) -> dict[str, list[str]]:
    """Each key Claude Code looks up, with the folders of this fleet that hang on it."""
    found: dict[str, list[str]] = {}
    for folder in fleet_folders(root, fleet):
        key = trust_key(folder)
        users = found.setdefault(key, [])
        if key != str(folder.resolve()):
            users.append(str(folder.relative_to(root)))
    return found


def check(root: Path, fleet: dict) -> int:
    """`trust --check`: one line per key, read only. 0 all trusted, 1 some are not, 2 the file cannot be read."""
    found = keyed(root, fleet)
    try:
        entries = projects().get("projects", {})
        states = {key: bool(entries.get(key, {}).get(KEY)) for key in found}
    except (OSError, ValueError, AttributeError) as error:
        print(f"{config_file()} could not be read ({error}): nothing is known about trust", file=sys.stderr)
        return 2
    for key, users in found.items():
        print(f"{'trusted  ' if states[key] else 'untrusted'} {key}" + (f"  (for {', '.join(users)})" if users else ""))
    return 0 if all(states.values()) else 1


def command(root: Path, args: list[str]) -> int:
    """`trust [--check|--run]`: without --run, list the keys that would be marked and change nothing."""
    fleet = load_fleet(root)
    if "--check" in args:
        return check(root, fleet)
    if not allowed(fleet):
        print('the trust gate is off for this fleet ("gates": {"trust": "off"}): trust each folder by running claude in it', file=sys.stderr)
        return 2
    if "--run" in args and os.environ.get("SDLC_AGENT_WORKSPACE"):
        print("only the owner trusts folders: run this from your own shell, not from a fleet session", file=sys.stderr)
        return 2
    folders = fleet_folders(root, fleet)
    if "--run" not in args:
        print(json.dumps({"would_trust": list(keyed(root, fleet)), "file": str(config_file())}, indent=2))
        return 0
    return grant(root, folders)


def grant(root: Path, folders: list[Path]) -> int:
    """Mark the folders, then remember the owner's yes; a file we cannot update records neither."""
    try:
        marked = list(dict.fromkeys(mark(folders)))
    except (OSError, ValueError) as error:
        print(f"nothing trusted: {config_file()} could not be read or written ({error})", file=sys.stderr)
        return 2
    marker(root).write_text(json.dumps({"trusted_at": time.time()}) + "\n")
    print(json.dumps({"trusted": marked, "file": str(config_file())}, indent=2))
    return 0
