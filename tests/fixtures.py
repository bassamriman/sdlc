"""Build a fixture once, copy it per test: repositories, remotes, worktrees and stores are the slow part of most tests.

A copy is the test's own folder. Git writes absolute paths (remote URLs, worktree links, alternates, insteadOf), so every
file and link of a copy that names the template is pointed at the copy; test_fixtures.py proves a change to one copy is
invisible to another. What a build writes outside its folder (HOME, the data folder) happens once, not per test: a test
that depends on it builds its own. Python 3.9+."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import test_leftovers  # noqa: E402

test_leftovers.claim()  # a lone module that only builds fixtures tidies up too

_built: dict = {}


def template(key: str, build: Callable[[Path], Any]) -> tuple[Path, Any]:
    """The folder `build` filled and what it returned; built on first use, removed with the run's folder."""
    if key not in _built:
        folder = Path(tempfile.mkdtemp(prefix="sdlc-template-")).resolve()
        _built[key] = (folder, build(folder))
    return _built[key]


def copy_of(key: str, build: Callable[[Path], Any], into: Path) -> tuple[Path, Any]:
    """Fill the empty folder `into` with a private copy of the template; returns the template's folder and value."""
    source, value = template(key, build)
    shutil.copytree(source, into, symlinks=True, dirs_exist_ok=True)
    repoint(into, str(source), str(into))
    return source, value


def repoint(folder: Path, old: str, new: str) -> None:
    """Every file content and link target under `folder` that names `old` names `new` instead."""
    before, after = os.fsencode(old), os.fsencode(new)
    for parent, folders, files in os.walk(folder):
        for name in folders + files:
            path = os.path.join(parent, name)
            if os.path.islink(path):
                target = os.readlink(path)
                if old in target:
                    os.remove(path)
                    os.symlink(target.replace(old, new), path)
            elif name in files:
                with open(path, "rb") as handle:
                    data = handle.read()
                if before in data:
                    os.chmod(path, os.stat(path).st_mode | 0o200)
                    with open(path, "wb") as handle:
                        handle.write(data.replace(before, after))
