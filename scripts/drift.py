#!/usr/bin/env python3
"""Is the plugin checkout behind its origin? Local refs only, so session start never waits on the network; a detached `git fetch` refreshes them at most hourly."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import record

FETCH_EVERY_SECONDS = 3600


def git(root: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def behind(root: Path) -> int | None:
    """Commits on the upstream branch that HEAD lacks; None when this is no repo or the branch tracks nothing."""
    if git(root, "rev-parse", "--show-toplevel") not in (str(root), str(root.resolve())):
        return None  # a plugin cache folder inside some other repo (a dotfiles checkout) is not the plugin's own checkout
    counted = git(root, "rev-list", "--count", "HEAD..@{upstream}")
    return int(counted) if counted and counted.isdigit() else None


def refresh(root: Path) -> None:
    marker = record.data_dir() / "plugin-fetch.at"
    if marker.exists() and time.time() - marker.stat().st_mtime < FETCH_EVERY_SECONDS:
        return
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    subprocess.Popen(["git", "-C", str(root), "fetch", "-q"], env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def line(root: Path) -> str | None:
    count = behind(root)
    if not count:
        return None
    return f"sdlc plugin is {count} commit{'s' if count != 1 else ''} behind its origin: python3 {root / 'scripts' / 'fleet.py'} plugin --update"


if __name__ == "__main__":
    print(line(Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent)) or "up to date")
