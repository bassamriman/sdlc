#!/usr/bin/env python3
"""Folder trust, once per fleet. The owner runs `fleet.py trust --run`; from then on the plugin marks each folder it creates the
documented manual way, `projects.<repository>.hasTrustDialogAccepted` in Claude Code's own .claude.json. Nothing else in that
file changes. Only folders inside the fleet's root are ever marked, and no fleet that a session could have made is."""
from __future__ import annotations

import contextlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import BinaryIO, NamedTuple

import bus
import gates
from fleet_core import _load, load_fleet, repo_dir, shared_dir, standing_names

KEY = "hasTrustDialogAccepted"
GIT_SECONDS = 10
TRIES = 5
OWED = "another program wrote it again before its earlier change could be put back; that change may be lost"


class Unanswered(OSError):
    """git did not say which repository a folder belongs to: it is not trusted."""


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
    try:
        found = subprocess.run(["git", "-C", str(folder), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                               capture_output=True, text=True, timeout=GIT_SECONDS, check=False)
    except subprocess.TimeoutExpired as error:
        raise Unanswered(f"git did not answer in {GIT_SECONDS}s for {folder}") from error
    common = Path((found.stdout or "").strip() or "-")
    return str(common.parent.resolve() if common.name == ".git" else folder.resolve())


def shown_key(folder: Path) -> str:
    """The key to name in a message: the folder itself when git does not answer."""
    try:
        return trust_key(folder)
    except Unanswered:
        return str(folder.resolve())


def is_trusted(folder: Path) -> bool:
    try:
        return bool(projects().get("projects", {}).get(trust_key(folder), {}).get(KEY))
    except (OSError, ValueError, AttributeError):
        return False


class Lost(NamedTuple):
    """A change we replaced: another program's content, and what we had written over it."""

    theirs: bytes
    ours: bytes


def content(file: Path) -> bytes | None:
    """None only for no file: an empty one is being written by someone and is never taken as ours to fill."""
    try:
        return file.read_bytes()
    except FileNotFoundError:
        return None


def parsed(text: bytes | None, keys: list[str]) -> dict:
    """The file's content; ValueError when it is half written or not the shape Claude Code writes."""
    data = {} if text is None else json.loads(text)
    entries = data.setdefault("projects", {}) if isinstance(data, dict) else None
    if not isinstance(entries, dict) or not all(isinstance(entries.get(key, {}), dict) for key in keys):
        raise ValueError("its content is not the shape expected")
    return data


def with_keys(text: bytes | None, keys: list[str]) -> dict:
    data = parsed(text, keys)
    for key in keys:
        data["projects"][key] = {**data["projects"].get(key, {}), KEY: True}
    return data


def holds(text: bytes | None, keys: list[str]) -> bool:
    entries = parsed(text, keys)["projects"]
    return all(entries.get(key, {}).get(KEY) for key in keys)


def settled(held: BinaryIO) -> bytes:
    """What the other program wrote into the file we replaced, read until it is whole."""
    for attempt in range(TRIES):
        time.sleep(0.05 * attempt)
        held.seek(0)
        late = held.read()
        with contextlib.suppress(ValueError):
            json.loads(late)
            return late
    raise OSError("another program's change to it could not be read back and may be lost")


def beside(file: Path, data: dict) -> Path:
    """The new content in a scratch file of the same folder, ready to be swapped in."""
    mode = file.stat().st_mode & 0o777 if file.exists() else 0o600
    handle, scratch = tempfile.mkstemp(dir=file.parent, prefix=".claude.json.")
    with os.fdopen(handle, "w") as out:
        json.dump(data, out, indent=2)
    os.chmod(scratch, mode)
    return Path(scratch)


def swap(file: Path, keys: list[str], lost: Lost | None) -> tuple[bool, Lost | None]:
    """One read, change and replace. (True, None) when our keys are there and nobody's change was lost; else False, with
    the change to put back when ours replaced one."""
    seen = content(file)
    if lost and seen != lost.ours:
        raise OSError(OWED)
    if not lost and seen is not None and holds(seen, keys):
        return True, None
    scratch = beside(file, with_keys(lost.theirs if lost else seen, keys))
    ours = scratch.read_bytes()
    held = file.open("rb") if file.exists() else None  # the file we replace, readable after it lost its name
    try:
        if content(file) != seen:
            return False, lost
        os.replace(scratch, file)
        if held and held.read() != seen:
            if lost:
                raise OSError(OWED)  # keeping this one would drop the one we were putting back
            return False, Lost(settled(held), ours)
        return holds(content(file), keys), None
    finally:
        scratch.unlink(missing_ok=True)
        if held:
            held.close()


def mark_keys(keys: list[str]) -> None:
    """Claude Code writes this file too and cannot be locked out: do our part at once, look again, try a few times."""
    file = config_file().resolve()  # a dotfiles symlink stays a link
    lost, fault = None, OSError("another program kept changing it")
    for attempt in range(TRIES):
        time.sleep(0.05 * attempt)
        try:
            done, lost = swap(file, keys, lost)
        except ValueError as error:  # half written by another program, or not ours to understand
            fault = error
            continue
        if done:
            return
    raise OSError(OWED) if lost else fault


def mark(folders: list[Path]) -> list[str]:
    keys = [trust_key(f) for f in folders]
    mark_keys(keys)
    return keys


def marker(root: Path) -> Path:
    """The owner's yes, outside every agent's and the orchestrator's workspace, so no session can write it."""
    return root / ".sdlc" / "trusted.json"


def names_folders(spec) -> bool:
    """A fleet.json whose agents and standing agents can be listed."""
    if not isinstance(spec, dict):
        return False
    agents, standing = spec.get("agents", []), spec.get("standing", [])
    if not (isinstance(agents, list) and isinstance(standing, list)):
        return False
    return all(isinstance(a, dict) and isinstance(a.get("name"), str) for a in agents) and all(isinstance(a, dict) for a in standing)


def parent_folder_of(root: Path) -> str | None:
    """The other fleet's folder this root lies in: a session works there, so it could have made this fleet. Judged by the
    disk, since a session can clear its variables."""
    real = root.resolve()
    for parent in real.parents:
        definition = parent / ".sdlc" / "fleet.json"
        if not definition.exists():
            continue
        spec = _load(definition, None)
        if not names_folders(spec):
            return f"it lies under {parent}, whose fleet.json cannot be read"
        first = real.relative_to(parent).parts[0]
        folders = [bus.ORCHESTRATOR, shared_dir(parent).name, *standing_names(parent), *(str(a.get("name")) for a in spec.get("agents", []))]
        if first.casefold() in (f.casefold() for f in folders):
            return f"it lies in {parent / first}, a folder a session of another fleet works in"
    return None


def unsafe(root: Path) -> str | None:
    """Why nothing of this fleet may be marked: a session could have written the owner's yes."""
    if (root / ".sdlc").is_symlink() or marker(root).is_symlink():
        return f"{marker(root)} is reached through a link"
    workspace = os.environ.get("SDLC_AGENT_WORKSPACE")
    if workspace and (Path(workspace).resolve() in (root.resolve(), *root.resolve().parents)):
        return "the fleet lies in this session's own workspace"
    return parent_folder_of(root)


def own_key(root: Path, folder: Path) -> tuple[str, str | None]:
    """The key to mark, resolved now and used as it is, and why it may not be: only what lies inside the root."""
    try:
        key = trust_key(folder)
    except Unanswered:
        return str(folder), "git did not answer"
    return key, None if root.resolve() in Path(key).parents else f"it leads outside the fleet, to {key}"


def owners_yes(root: Path) -> bool:
    """The saved yes, proven where no session may write: trust --run also marked the orchestrator's folder in Claude
    Code's file. A marker alone is only a file in the fleet."""
    if not marker(root).exists():
        return False
    try:
        entries = projects().get("projects", {})
        return bool(entries.get(str(root.resolve() / bus.ORCHESTRATOR), {}).get(KEY))
    except (OSError, ValueError, AttributeError):
        return False


def allowed(fleet: dict) -> bool:
    return gates.parse(gates.encode(fleet))["trust"] != "off"


def mark_new(root: Path, fleet: dict, folder: Path) -> None:
    """A folder the plugin just made, in a fleet the owner trusted."""
    if not (owners_yes(root) and allowed(fleet)):
        return
    key, why = own_key(root, folder)
    if why := unsafe(root) or why:
        print(f"sdlc: {folder} skipped, not marked trusted: {why}", file=sys.stderr)
        return
    try:
        mark_keys([key])
    except (OSError, ValueError) as error:
        print(f"sdlc: {folder} not marked trusted, {config_file()} could not be updated ({error})", file=sys.stderr)


def created(root: Path, folder: Path) -> None:
    """mark_new for a caller that holds no fleet; nothing to read while the owner has not trusted it."""
    if marker(root).exists():
        mark_new(root, load_fleet(root), folder)


def refusal(root: Path, repo: Path) -> str | None:
    """Why launching here would die, naming the folder Claude Code looks up (a worktree's store), and the one way out;
    None when it is already trusted."""
    if not (repo / ".git").exists() or is_trusted(repo):
        return None
    folder = shown_key(repo)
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


def sorted_out(root: Path, fleet: dict) -> tuple[dict[str, list[str]], list[str]]:
    """(each key Claude Code looks up with the folders of this fleet that hang on it, one line per folder skipped)."""
    found: dict[str, list[str]] = {}
    skipped = []
    for folder in fleet_folders(root, fleet):
        key, why = own_key(root, folder)
        if why:
            skipped.append(f"skipped: {folder.relative_to(root)}: {why}")
            continue
        users = found.setdefault(key, [])
        if key != str(folder.resolve()):
            users.append(str(folder.relative_to(root)))
    return found, skipped


def check(root: Path, fleet: dict) -> int:
    """`trust --check`: one line per key, read only. 0 all trusted, 1 some are not or are skipped, 2 the file cannot be read."""
    found, skipped = sorted_out(root, fleet)
    try:
        entries = projects().get("projects", {})
        states = {key: bool(entries.get(key, {}).get(KEY)) for key in found}
    except (OSError, ValueError, AttributeError) as error:
        print(f"{config_file()} could not be read ({error}): nothing is known about trust", file=sys.stderr)
        return 2
    for key, users in found.items():
        print(f"{'trusted  ' if states[key] else 'untrusted'} {key}" + (f"  (for {', '.join(users)})" if users else ""))
    for line in skipped:
        print(line)
    return 0 if all(states.values()) and not skipped else 1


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
    if "--run" in args and (why := unsafe(root)):
        print(f"nothing trusted: {why}", file=sys.stderr)
        return 2
    found, skipped = sorted_out(root, fleet)
    if "--run" not in args:
        print(json.dumps({"would_trust": list(found), "skipped": skipped, "file": str(config_file())}, indent=2))
        return 0
    return grant(root, list(found), skipped)


def grant(root: Path, keys: list[str], skipped: list[str]) -> int:
    """Mark the keys, then remember the owner's yes; a file we cannot update records neither. 1 when a folder was skipped."""
    try:
        mark_keys(keys)
    except (OSError, ValueError) as error:
        print(f"nothing trusted: {config_file()} could not be read or written ({error})", file=sys.stderr)
        return 2
    marker(root).write_text(json.dumps({"trusted_at": time.time()}) + "\n")
    print(json.dumps({"trusted": keys, "file": str(config_file())}, indent=2))
    for line in skipped:
        print(line, file=sys.stderr)
    return 1 if skipped else 0
