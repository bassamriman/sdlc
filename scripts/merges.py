"""One row for every PR merged into a fleet's base, whoever opened it and whatever its agent saved. A repository is asked
about only when its base tip moved; while gh fails, the rows come from the merge commits on the base."""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import followups
import record
from fleet_core import _load, _store, load_fleet, repo_dir
from fleet_store import source_of, store_dir

PROBE_SECONDS, FETCH_SECONDS, LIST_SECONDS = 30, 60, 60
READ_SECONDS = 20  # per sweep, for reading what merges repaired; the rest is read when the tip next moves
LIMIT = 1000  # a large repository takes longer to list than gh_out's 20s allows, hence LIST_SECONDS
FIELDS = "number,url,title,state,createdAt,mergedAt,closedAt,mergeCommit,headRefName,additions,deletions,changedFiles"
SLUG = re.compile(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$")
PR_PATH = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
MERGE_SUBJECT = re.compile(r"^Merge pull request #(\d+)(?: from [^/\s]+/(\S+))?|\(#(\d+)\)$")


class Source(NamedTuple):
    """One source repository of the fleet: a folder to run git and gh in, and the branches its agents work on."""
    key: str
    repo: Path
    base: str
    epic: str
    agents: dict
    history_before: dt.datetime | None = None  # set on a first look: what merged earlier is history


def ledger(root: Path) -> Path:
    return root / "orchestrator" / "merges.json"


def read_ledger(root: Path) -> dict:
    """{"tips": {source: sha}, "seen": {owner/name#number: what a merge needs later}, "named": sources whose rows carry their
    agents}. The old form was a list of URLs."""
    stored = _load(ledger(root), {})
    if isinstance(stored, list):
        return {"tips": {}, "seen": {key: {} for url in stored if (key := key_of(str(url)))}, "named": {}}
    stored = stored if isinstance(stored, dict) else {}
    return {part: stored[part] if isinstance(stored.get(part), dict) else {} for part in ("tips", "seen", "named")}


def key_of(url: str) -> str | None:
    """GitHub ignores letter case in owner/name, and a remote may be typed in any: one PR, one key."""
    found = PR_PATH.search(url)
    return f"{found.group(1).lower()}#{found.group(2)}" if found else None


def sources(root: Path) -> list[Source]:
    """One per GitHub repository: fleet.json may spell one two ways, each with its own store, and a sweep that knew only
    one spelling's branches would name no agent for the others'."""
    fleet = load_fleet(root)
    grouped: dict = {}
    for agent in fleet["agents"]:
        grouped.setdefault(store_dir(root, agent).name, []).append(agent)
    found: dict = {}
    for key, agents in grouped.items():
        folders = [store_dir(root, agents[0]), *(repo_dir(root, a) for a in agents)]
        repo = next((f for f in folders if f.exists()), None)
        if repo and source_of(agents[0]):
            branches = {a.get("branch"): a["name"] for a in agents}
            slug = SLUG.search(git(repo, "config", "--get", f"remote.{remote_of(repo)}.url") or "")
            same = slug.group(1).lower() if slug else key
            if same in found:
                found[same] = found[same]._replace(agents={**branches, **found[same].agents})
            else:
                found[same] = Source(key, repo, fleet.get("base", "main"), fleet["name"], branches)
    return list(found.values())


def git(repo: Path, *args: str, timeout: int = PROBE_SECONDS) -> str | None:
    try:
        ran = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout, check=False,
                             env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.TimeoutExpired):
        return None
    return ran.stdout.strip() if ran.returncode == 0 else None


def remote_of(repo: Path) -> str:
    """A clone of a local checkout has it as origin; the merges are on the `github` remote beside it."""
    return "github" if git(repo, "config", "--get", "remote.github.url") else "origin"


def tip_of(source: Source) -> str | None:
    out = git(source.repo, "ls-remote", remote_of(source.repo), f"refs/heads/{source.base}")
    return out.split()[0] if out else None


def fetched(source: Source) -> bool:
    return git(source.repo, "fetch", "-q", remote_of(source.repo), source.base, timeout=FETCH_SECONDS) is not None


def pr_list(repo: Path, base: str) -> list | None:
    """Every PR against the base; None when gh did not answer."""
    try:
        ran = subprocess.run(["gh", "pr", "list", "--state", "all", "--base", base, "--limit", str(LIMIT), "--json", FIELDS],
                             cwd=repo, capture_output=True, text=True, timeout=LIST_SECONDS, check=False)
        answer = json.loads(ran.stdout) if ran.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return answer if isinstance(answer, list) else None


def moment(stamp: str) -> dt.datetime:
    return dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def minutes_open(answer: dict) -> float:
    return round((moment(answer["mergedAt"]) - moment(answer["createdAt"])).total_seconds() / 60, 1)


def write_row(source: Source, kind: str, row: dict) -> None:
    name = str(key_of(row["url"])).split("#")[0].split("/")[1]
    record.append({"kind": kind, "cwd": name, "epic": source.epic, **{k: v for k, v in row.items() if k != "agent" or v}})


def remember(book: dict, row: dict) -> None:
    book["seen"][key_of(row["url"])] = {part: row[part] for part in ("url", "number", "merged_at", "agent")}


def merged_row(source: Source, pr: dict) -> dict:
    row = {"url": pr["url"], "number": pr["number"], "merged_at": pr["mergedAt"], "agent": source.agents.get(pr.get("headRefName")),
           "minutes": minutes_open(pr), "merge_commit": (pr.get("mergeCommit") or {}).get("oid"), "additions": pr.get("additions"),
           "deletions": pr.get("deletions"), "files": pr.get("changedFiles"), "revert": str(pr.get("title", "")).startswith("Revert ")}
    old = source.history_before is not None and moment(pr["mergedAt"]) < source.history_before
    return {**row, "backfill": True} if old else row


def note(book: dict, source: Source, pr: dict) -> None:
    """One PR as gh reports it: a row the first time it is seen merged or closed, nothing while it is open."""
    if not key_of(pr["url"]):
        return  # not a github.com PR
    before = book["seen"].get(key_of(pr["url"]))
    if pr["state"] == "MERGED":
        row = merged_row(source, pr)
        if before is None or before.get("closed"):
            write_row(source, "merge", row)
        if not (before or {}).get("merged_at"):  # an entry from the old list gets its details, not a second row
            remember(book, row)
        elif not before.get("agent"):
            before["agent"] = row["agent"]
    elif pr["state"] == "CLOSED" and before is None:
        row = {"url": pr["url"], "number": pr["number"], "closed_at": pr["closedAt"], "agent": source.agents.get(pr.get("headRefName"))}
        write_row(source, "pr-closed", row)
        book["seen"][key_of(pr["url"])] = {"closed": True}


def git_row(source: Source, slug: str, entry: str) -> dict | None:
    """The row for one first-parent commit of the base, when its subject names a PR."""
    sha, committed, subject, body = [*entry.split("\x1f"), ""][:4]
    if not (found := MERGE_SUBJECT.search(subject)):
        return None
    number = int(found.group(1) or found.group(3))
    title = next(iter(body.strip().splitlines()), "") if found.group(1) else subject  # a merge commit keeps the title in its body
    merged_at = moment(committed).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"url": f"https://github.com/{slug}/pull/{number}", "number": number, "merged_at": merged_at, "merge_commit": sha,
            "agent": source.agents.get(found.group(2)), "revert": title.startswith("Revert "), "source": "git"}


def known_merge(pr: dict) -> followups.Merge:
    return followups.Merge(pr["number"], (pr.get("mergeCommit") or {}).get("oid") or "", pr["url"], moment(pr["mergedAt"]),
                           moment(pr.get("createdAt") or pr["mergedAt"]), pr.get("additions"), pr.get("deletions"))


def listed_merges(answer: list) -> dict:
    """What gh listed as merged into the base, by number."""
    return {pr["number"]: known_merge(pr)
            for pr in answer if pr["state"] == "MERGED" and key_of(pr["url"])}


def is_history(source: Source, merge: followups.Merge, before: frozenset) -> bool:
    """Known before this sweep, or merged before the first one: read after the fact, not as it happened."""
    return key_of(merge.url) in before or (source.history_before is not None and merge.merged_at < source.history_before)


class Reading(NamedTuple):
    """One sweep's reading of followups, shared by its repositories: the seconds left, and how to store the ledger."""
    seconds: list[float]
    save: Callable[[], None]


def read_followups(book: dict, source: Source, known: dict, before: frozenset, reading: Reading) -> None:
    """One followup row per merge, once, newest first. A commit that is missing is fetched first; a failed fetch leaves
    its merge for later, and so does the first reading that runs out of time. Only reading spends the seconds, not GitHub
    or a fetch. `before`: the keys the ledger held when this visit began."""
    unread = [m for m in sorted(known.values(), key=lambda m: m.merged_at, reverse=True)
              if (entry := book["seen"].get(key_of(m.url))) is not None and not entry.get("read")]
    if not unread or reading.seconds[0] <= 0:
        return
    here = followups.present(source.repo, [m.sha for m in unread])
    if len(here) < len(unread) and not fetched(source):
        unread = [m for m in unread if m.sha in here]
    reading.save()  # the rows of the merges themselves are already written
    for merge in unread:
        if reading.seconds[0] <= 0:
            return
        started = time.monotonic()
        row = followups.reading(source.repo, merge, known)
        reading.seconds[0] -= time.monotonic() - started
        entry = book["seen"][key_of(merge.url)]
        if row.pop("slow", False) and not entry.get("slow"):
            entry["slow"] = True
        else:
            write_row(source, "followup", {**row, "history": is_history(source, merge, before)})
            entry["read"] = True
        reading.save()


def from_git(book: dict, source: Source, span: str) -> None:
    """The merge commits between two tips of the base, for when gh cannot say."""
    slug = SLUG.search(git(source.repo, "config", "--get", f"remote.{remote_of(source.repo)}.url") or "")
    log = git(source.repo, "log", "--first-parent", "--reverse", "--format=%H%x1f%cI%x1f%s%x1f%b%x1e", span)
    if not slug or not log:
        return
    for entry in filter(None, (e.strip() for e in log.split("\x1e"))):
        row = git_row(source, slug.group(1), entry)
        if row and key_of(row["url"]) not in book["seen"]:
            write_row(source, "merge", row)
            remember(book, row)


def visit(book: dict, source: Source, reading: Reading) -> None:
    """The noted tip moves only after gh answered, so a failure is asked about again at the next step. Rows read from git
    alone get no followup: without GitHub's opening time and counts a reading could pass as complete."""
    noted, tip = book["tips"].get(source.key), tip_of(source)
    if not tip or (tip == noted and source.key in book["named"]):
        return
    started = dt.datetime.now(dt.timezone.utc)
    answer = pr_list(source.repo, source.base)
    if answer is not None:
        first_look = source._replace(history_before=None if noted else started)
        before = frozenset(key for key, entry in book["seen"].items() if entry.get("merged_at"))
        for pr in answer:
            note(book, first_look, pr)
        read_followups(book, first_look, listed_merges(answer), before, reading)
        book["tips"][source.key] = tip
        book["named"][source.key] = True
    elif noted and tip != noted and fetched(source):
        from_git(book, source, f"{noted}..{tip}")


def sweep(root: Path, done: list[str]) -> None:
    """Called on every orchestrate step. `done` is unused: merges are read from the base, not from agents. The lock keeps two
    steps from logging one merge twice; a step that finds it held leaves the sweep to its holder."""
    if not record.enabled():
        return
    ledger(root).parent.mkdir(exist_ok=True)
    with ledger(root).with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        book = read_ledger(root)
        reading = Reading([READ_SECONDS], lambda: _store(ledger(root), book))
        for source in sources(root):
            try:
                visit(book, source, reading)
            except (ValueError, KeyError, TypeError, AttributeError, IndexError, OSError):  # one bad answer must not cost the other repositories theirs
                continue
            finally:
                _store(ledger(root), book)  # after each source: a row and its ledger entry must not part


def recent(root: Path, hours: float = 24) -> list[dict]:
    """What merged in the last `hours`, newest first: {url, number, merged_at, agent}. Read from the ledger, never from GitHub."""
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)
    found = []
    for entry in read_ledger(root)["seen"].values():
        try:
            if (at := moment(entry["merged_at"])) >= since:
                found.append((at, {part: entry.get(part) for part in ("url", "number", "merged_at", "agent")}))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return [merge for _, merge in sorted(found, key=lambda pair: pair[0], reverse=True)]
