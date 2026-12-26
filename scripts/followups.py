"""Was a merge followed by a fix? Read from git once, when a merge is first seen: the `Repairs:` line of its design record.
One `followup` telemetry row per merge; nothing here asks GitHub. Python 3.9+."""
from __future__ import annotations

import datetime as dt
import os
import re
import subprocess
from pathlib import Path
from typing import NamedTuple

GIT_SECONDS = 10
DESIGN = "docs/design"
LINE = re.compile(r"^Repairs:[ \t]*(\S.*)$", re.MULTILINE)
NAMED = re.compile(r"#?(\d+)|https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)/?")


class Merge(NamedTuple):
    number: int
    sha: str
    url: str
    merged_at: dt.datetime
    opened_at: dt.datetime


class Unread(Exception):
    """git could not answer: the merge is unknown, never clean."""


def git(repo: Path, *args: str, seconds: float = GIT_SECONDS) -> str:
    try:
        ran = subprocess.run(["git", "-C", str(repo), "-c", "core.quotepath=off", *args], capture_output=True, timeout=seconds,
                             check=False, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.TimeoutExpired) as failed:
        raise Unread(f"git {args[0]} did not answer") from failed
    if ran.returncode:
        raise Unread(f"git {args[0]} failed")
    return ran.stdout.decode("utf-8", "replace")


def has_commit(repo: Path, sha: str) -> bool:
    try:
        git(repo, "cat-file", "-e", f"{sha}^{{commit}}")
    except Unread:
        return False
    return True


def declared(repo: Path, sha: str) -> list[str]:
    """What the `Repairs:` lines say, from the design records this merge changed, as they are in the merge commit."""
    changed = git(repo, "diff", "--name-only", "--diff-filter=AMR", f"{sha}^1", sha, "--", DESIGN)
    return [found.strip() for path in changed.splitlines() for found in LINE.findall(git(repo, "show", f"{sha}:{path}"))]


def number_of(word: str, merge: Merge) -> int | None:
    found = NAMED.fullmatch(word)
    if not found:
        return None
    if found.group(2) and f"github.com/{found.group(2)}/".lower() not in merge.url.lower():
        return None
    return int(found.group(1) or found.group(3))


def hours(earlier: Merge, later: Merge) -> float:
    return round((later.merged_at - earlier.merged_at).total_seconds() / 3600, 1)


def named(lines: list[str], merge: Merge, known: dict) -> tuple[list | None, list[str]]:
    """(repaired, unreadable); repaired is None when there is no line at all, [] for `none`."""
    if not lines:
        return None, []
    words = [w for line in lines for w in re.split(r"[,\s]+", line) if w and w.rstrip(".").lower() != "none"]
    repaired, unreadable = {}, []
    for word in words:
        earlier = known.get(number_of(word.rstrip("."), merge))
        if earlier and earlier.merged_at < merge.opened_at:
            repaired[earlier.number] = {"url": earlier.url, "hours": hours(earlier, merge)}
        else:
            unreadable.append(word[:80])
    return [repaired[n] for n in sorted(repaired)], unreadable


def reading(repo: Path, merge: Merge, known: dict) -> dict:
    """The fields of one merge's followup row. `known` holds the repository's merged pull requests by number."""
    row = {"url": merge.url, "merged_at": merge.merged_at.strftime("%Y-%m-%dT%H:%M:%SZ")}
    try:
        repaired, unreadable = named(declared(repo, merge.sha), merge, known)
    except Unread as failed:
        return {**row, "repairs": None, "unreadable": [], "unknown": str(failed)}
    return {**row, "repairs": repaired, "unreadable": unreadable}
