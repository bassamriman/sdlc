"""Was a merge followed by a fix? Read from git once, when a merge is first seen: the `Repairs:` line of its design record,
and as a second opinion the earlier merges whose code lines it removed or changed.
One `followup` telemetry row per merge; nothing here asks GitHub. Python 3.9+."""
from __future__ import annotations

import datetime as dt
import os
import re
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import NamedTuple

GIT_SECONDS = 10
BUDGET_SECONDS = 1.0  # for the declared line of one merge; over it the reading is slow
LINES_SECONDS = 5.0  # for its changed lines: blame on a busy repository needs more
DIFF_CHARS = 2_000_000  # parsing a longer diff would not fit the budget
UNREADABLE_KEPT = 20
WINDOW = dt.timedelta(days=14)
DESIGN = "docs/design"
LINE = re.compile(r"^Repairs:[ \t]*(\S.*)$", re.MULTILINE)
NAMED = re.compile(r"#?(\d{1,9})|https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d{1,9})/?")


class Merge(NamedTuple):
    number: int
    sha: str
    url: str
    merged_at: dt.datetime
    opened_at: dt.datetime
    additions: int | None = None  # as GitHub counts the whole pull request, when it said
    deletions: int | None = None


class Unread(Exception):
    """git could not answer: the merge is unknown, never clean."""


class Slow(Unread):
    """Out of time: worth one more try."""


def git(repo: Path, *args: str, seconds: float = GIT_SECONDS) -> str:
    try:
        ran = subprocess.run(["git", "-C", str(repo), "-c", "core.quotepath=off", *args], capture_output=True, timeout=seconds,
                             check=False, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except subprocess.TimeoutExpired as failed:
        raise Slow(f"git {args[0]} did not answer in time") from failed
    except OSError as failed:
        raise Unread(f"git {args[0]} did not answer") from failed
    if ran.returncode:
        raise Unread(f"git {args[0]} failed")
    return ran.stdout.decode("utf-8", "replace")


def present(repo: Path, shas: list[str]) -> set:
    """Which of these commits are here, from one git call."""
    try:
        ran = subprocess.run(["git", "-C", str(repo), "cat-file", "--batch-check=%(objecttype)"], timeout=GIT_SECONDS, check=False,
                             input="".join(f"{sha or '-'}\n" for sha in shas), capture_output=True, text=True)
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return {sha for sha, kind in zip(shas, ran.stdout.splitlines()) if kind == "commit"}


class Reader(NamedTuple):
    """git on one repository, until a deadline."""
    repo: Path
    until: float

    def __call__(self, *args: str) -> str:
        if (left := self.until - time.monotonic()) <= 0:
            raise Slow("too large to read in time")
        return git(self.repo, *args, seconds=left)


def declared(read: Reader, sha: str) -> list[str]:
    """What the `Repairs:` lines say, from the design records this merge changed, as they are in the merge commit."""
    changed = read("diff", "--name-only", "--diff-filter=AMR", f"{sha}^1", sha, "--", DESIGN)
    return [found.strip() for path in changed.splitlines() for found in LINE.findall(read("show", f"{sha}:{path}"))]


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
    return [repaired[n] for n in sorted(repaired)], unreadable[:UNREADABLE_KEPT]


NOT_CODE = re.compile(r"(^|/)(tests?|__tests__|spec|docs?|vendor|node_modules)/|(^|/)test_[^/]*$|[._](test|spec)\.\w+$"
                      r"|\.(md|txt|rst|json|lock|ya?ml|toml|csv|snap|svg)$", re.IGNORECASE)
HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? ")
TRIVIAL = re.compile(r"(from |import |#|//|\"\"\")")  # and anything shorter than 8 characters


class Hunk(NamedTuple):
    path: str
    start: int
    removed: tuple[str, ...]
    added: tuple[str, ...]


def squashed(lines: tuple[str, ...]) -> str:
    """Without what a formatter adds or takes: blanks, commas, brackets, continuations."""
    return re.sub(r"[\s,()\\]+", "", "".join(lines))


def hunks(diff: str) -> list[Hunk]:
    found: list[Hunk] = []
    path, start, removed, added = "", 0, [], []
    for line in [*diff.split("\n"), "diff end"]:
        if line.startswith(("@@", "diff ")):
            if start:
                found.append(Hunk(path, start, tuple(removed), tuple(added)))
            start, removed, added = 0, [], []
        if line.startswith("diff "):
            path = ""
        elif not start and line.startswith("--- a/"):
            path = line[6:].rstrip("\t")
        elif path and (at := HUNK.match(line)):
            start = int(at.group(1)) if at.group(2) != "0" else 0
        elif start and line.startswith("-"):
            removed.append(line[1:])
        elif line.startswith("+") and not line.startswith("+++ "):
            added.append(line[1:])
    return found


def rewritten(diff: str) -> dict:
    """path -> the old line numbers really removed or changed: not moved elsewhere in this merge, not only reformatted."""
    moved = Counter(line[1:].strip() for line in diff.split("\n") if line.startswith("+") and not line.startswith("+++ "))
    found: dict = {}
    for hunk in hunks(diff):
        if NOT_CODE.search(hunk.path) or squashed(hunk.removed) == squashed(hunk.added):
            continue
        for offset, text in enumerate(line.strip() for line in hunk.removed):
            if len(text) < 8 or TRIVIAL.match(text):
                continue
            if moved[text]:
                moved[text] -= 1
            else:
                found.setdefault(hunk.path, []).append(hunk.start + offset)
    return found


def branch_commits(graph: dict, base: set, sha: str) -> set:
    """The commits a merge brought: itself, and its branch back to where that meets the base."""
    found, todo = {sha}, list(graph.get(sha, [])[1:])
    while todo:
        commit = todo.pop()
        if commit in graph and commit not in base and commit not in found:
            found.add(commit)
            todo.extend(graph[commit])
    return found


def owners(read: Reader, merge: Merge, earlier: list[Merge]) -> dict:
    """commit -> the earlier merge that brought it, from one log call."""
    since = (merge.merged_at - WINDOW - WINDOW).isoformat()
    logged = read("log", f"--since={since}", "--format=%H %P", merge.sha)
    graph = {words[0]: words[1:] for line in logged.splitlines() if (words := line.split())}
    base, commit = set(), merge.sha
    while commit in graph:
        base.add(commit)
        commit = (graph[commit] or [""])[0]
    return {commit: m for m in earlier if m.sha in graph for commit in branch_commits(graph, base, m.sha)}


def whole(read: Reader, merge: Merge) -> None:
    """A squash and a rebase merge both leave one parent; after a rebase merge only the last commit is here."""
    if merge.additions is None or len(read("rev-list", "--parents", "-n", "1", merge.sha).split()) != 2:
        return
    counted = [line.split("\t") for line in read("diff", "--numstat", "-M", f"{merge.sha}^1", merge.sha).splitlines()]
    here = tuple(sum(int(row[i]) for row in counted if row[i] != "-") for i in (0, 1))
    if here != (merge.additions, merge.deletions):
        raise Unread("not all of its changes are in the merge commit")


def ranges(numbers: list[int]) -> list[str]:
    """blame's -L arguments, one per run of lines: one per line would pass the system's limit on arguments."""
    runs: list[list[int]] = []
    for number in numbers:
        if runs and number == runs[-1][1] + 1:
            runs[-1][1] = number
        else:
            runs.append([number, number])
    return [arg for first, last in runs for arg in ("-L", f"{first},{last}")]


def blamed(read: Reader, merge: Merge, by: dict) -> Counter:
    """How many of the lines this merge rewrote each earlier merge had written."""
    diff = read("diff", "-U0", "-M", "-w", "--no-color", "--no-ext-diff", "--diff-algorithm=histogram", "--src-prefix=a/",
                "--dst-prefix=b/", f"{merge.sha}^1", merge.sha)
    if len(diff) > DIFF_CHARS:
        raise Unread("too large to read in time")
    since = (merge.merged_at - WINDOW - dt.timedelta(days=1)).isoformat()  # bounds the walk for a long file
    counted: Counter = Counter()
    for path, numbers in rewritten(diff).items():
        lines = read("blame", "-w", "--porcelain", f"--since={since}", *ranges(numbers), f"{merge.sha}^1", "--", path)
        counted.update(by[found.group(1)].number for found in re.finditer(r"^([0-9a-f]{40,64}) \d+ \d+", lines, re.MULTILINE)
                       if found.group(1) in by)
    return counted


def candidates(read: Reader, merge: Merge, known: dict) -> list[dict]:
    """[{url, hours, lines}]: the merges of the 14 days before whose code lines this one removed or changed."""
    if read("rev-parse", "--is-shallow-repository").strip() != "false":
        raise Unread("a shallow clone")
    whole(read, merge)
    earlier = [m for m in known.values() if m.sha and m.number != merge.number and dt.timedelta() < merge.merged_at - m.merged_at <= WINDOW]
    if not earlier:
        return []
    counted = blamed(read, merge, owners(read, merge, earlier))
    return [{"url": known[n].url, "hours": hours(known[n], merge), "lines": counted[n]} for n in sorted(counted)]


def failure(failed: Unread) -> dict:
    return {"unknown": str(failed), **({"slow": True} if isinstance(failed, Slow) else {})}


def reading(repo: Path, merge: Merge, known: dict) -> dict:
    """The fields of one merge's followup row. `known` holds the repository's merged pull requests by number."""
    row = {"url": merge.url, "merged_at": merge.merged_at.strftime("%Y-%m-%dT%H:%M:%SZ")}
    read = Reader(repo, time.monotonic() + BUDGET_SECONDS)
    try:
        repaired, unreadable = named(declared(read, merge.sha), merge, known)
    except Unread as failed:
        return {**row, "repairs": None, "unreadable": [], "candidates": None, "unread_record": True, **failure(failed)}
    row = {**row, "repairs": repaired, "unreadable": unreadable}
    try:
        return {**row, "candidates": candidates(Reader(repo, time.monotonic() + LINES_SECONDS), merge, known)}
    except Unread as failed:
        return {**row, "candidates": None, **failure(failed)}
