"""`fleet.py land <PR url>`: run the base's own check on the tree the base would have after the merge, and write the verdict in
<root>/orchestrator/land/, where no agent may write. It merges nothing. Exit 0 green; 1 red or conflict; 2 it could not run;
3 only the owner can go on. Every path that ends early leaves no green verdict."""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
import re
import time
from pathlib import Path
from typing import NamedTuple

import events
import fleet_store
import record
import state as st
from check_queue import span
from fleet_core import gh_out, load_fleet
from land_holds import holds
from land_tree import (
    Stop,
    changes_of,
    clean,
    commit_tree_on_github,
    definition_of,
    fetched,
    github_remote,
    merged_tree,
    must,
    note_base,
    one_at_a_time,
    reuse,
    scrubbed,
    slot,
    source_slug,
)

PR = re.compile(r"https://github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)")
FIELDS = "number,headRefOid,baseRefName,isDraft,state,mergeCommit"
PASSING = ("pass", "ratchet")
IDENTITY = ("-c", "user.name=sdlc-land", "-c", "user.email=land@sdlc.invalid", "-c", "commit.gpgsign=false")


class Job(NamedTuple):
    """One run: the PR asked about and where its verdict goes."""
    root: Path
    url: str
    slug: str
    number: int
    agent: dict
    path: Path
    arrived: int = 0  # time_ns when this run was asked for: its place among those who wait
    queued: float = 0.0  # seconds it waited for another run of the same repository


class Merge(NamedTuple):
    """The fetched commits, the PR as gh reports it, and the store that holds them."""
    store: Path
    pr: dict
    base: str
    head: str


class Suite(NamedTuple):
    stack: dict
    steps: list[str]
    tree: Path


def land_dir(root: Path) -> Path:
    return root / "orchestrator" / "land"


def write(path: Path, verdict: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".tmp")
    part.write_text(json.dumps(verdict, indent=2) + "\n")
    os.replace(part, path)


def read(path: Path) -> dict | None:
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def revoke(path: Path) -> None:
    """A new run starts: what an older one said green is not current any more."""
    old = read(path)
    if old and old.get("green"):
        write(path, {**old, "green": False, "revoked": True})


def ask(root: Path, url: str) -> dict:
    try:
        found = json.loads(gh_out(root, "pr", "view", url, "--json", FIELDS))
        if set(FIELDS.split(",")) - set(found):
            raise ValueError
    except (ValueError, TypeError):
        raise Stop(2, f"gh gave no answer for {url} (offline, not signed in, or a gh too old for a field of {FIELDS})") from None
    return found


def timed(name: str, stack: dict, tree: Path) -> dict:
    import check  # lazy: check imports fleet, which imports this module

    started = time.monotonic()
    ready = stack.get("commands", {}).get(name) and name not in stack.get("unavailable", {})
    verdict = check.run_one(name, stack, tree) if ready else "missing"
    return {"step": name, "verdict": verdict, "seconds": round(time.monotonic() - started, 1)}


class Ran(NamedTuple):
    rows: list[dict]
    green: bool
    spent: dict  # seconds "waited" for a slot and "testing"


def run_steps(suite: Suite, log: Path, arrived: int) -> Ran:
    """Each step's row, up to the first that fails, and whether all of them and the perf gate passed. The steps' output goes
    to `log`; what is waited for before them is said at once."""
    import check
    import perf

    said, rows, green, began = io.StringIO(), [], False, time.monotonic()
    try:
        with slot({**suite.stack, "check": suite.steps}, arrived):
            started = time.monotonic()
            with contextlib.redirect_stdout(said), scrubbed():
                for name in suite.steps:
                    rows.append(timed(name, suite.stack, suite.tree))
                    if rows[-1]["verdict"] not in PASSING:
                        break
                green = rows[-1]["verdict"] in PASSING and perf.gate(suite.stack, suite.tree, check.note_step)
    finally:
        log.write_text(said.getvalue())
    return Ran(rows, green, {"waited": round(started - began, 2), "testing": round(time.monotonic() - started, 2)})


def facts(job: Job, merge: Merge, **found) -> dict:
    return {"url": job.url, "number": job.number, "base": merge.base, "head": merge.head, "tree": None, "definition": None, "steps": [],
            "green": False, "tested": False, "holds": [], "time": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),  # noqa: UP017 (Python 3.9)
            "plugin": record.commit_of(Path(__file__).resolve().parent.parent), **found}


def keep(job: Job, verdict: dict) -> None:
    """The verdict file and one usage row with the same facts, without file names."""
    write(job.path, verdict)
    row = {k: v for k, v in verdict.items() if k not in ("time", "plugin", "conflicts")}
    events.row("land", str(job.root), **{**row, "holds": [line.split(":")[0] for line in row["holds"]]})


def report(job: Job, verdict: dict) -> int:
    steps = ", ".join(f"{s['step']} {s['verdict']} {s['seconds']}s" for s in verdict["steps"])
    print(f"land {job.url}: {'green' if verdict['green'] else 'RED'}")
    print(f"steps: {steps}{'' if verdict['tested'] else ' (no test step ran)'}")
    print(f"output: {job.path.with_suffix('.log')}")
    print(f"waited {span(verdict['waited'])}, tested {span(verdict['testing'])}")
    if verdict["holds"]:
        print(f"the owner merges this one: {'; '.join(verdict['holds'])}")
        return 3
    if not verdict["green"]:
        return 1
    print(f"gh pr merge {job.url} --merge --match-head-commit {verdict['head']}")  # GitHub refuses it when the branch moved
    return 0


def conflicted(job: Job, merge: Merge, files: list[str]) -> int:
    keep(job, facts(job, merge, conflicts=files))
    print(f"land {job.url}: CONFLICT with {merge.pr['baseRefName']} in {', '.join(files)}")
    return 1


def prepare(job: Job, merge: Merge, tree: str) -> Suite:
    """The base's definition, and the merged tree as a commit checked out in the land worktree."""
    stack, steps = definition_of(merge.store, merge.base, merge.pr["baseRefName"])
    commit = must(merge.store, *IDENTITY, "commit-tree", tree, "-p", merge.base, "-p", merge.head, "-m", f"land #{job.number}")
    worktree = job.path.parent / job.path.stem.rsplit("-", 1)[0]
    reuse(merge.store, worktree, commit)
    clean(load_fleet(job.root), worktree)
    note_base(worktree, merge.base)
    return Suite(stack, steps, worktree)


def tried(job: Job, merge: Merge, tree: str) -> dict:
    """The verdict of the steps on the merged tree; none when a step could not start."""
    suite = prepare(job, merge, tree)
    log = job.path.with_suffix(".log")
    rows, green, spent = run_steps(suite, log, job.arrived)
    missing = next((s["step"] for s in rows if s["verdict"] == "missing"), None)
    if missing:
        raise Stop(2, f"step {missing} could not start in {suite.tree}: install its tool or the dependencies there, then run land again (output: {log})")
    import check

    ran = check.tested({s["step"]: s["verdict"] for s in rows})
    return facts(job, merge, tree=tree, definition=st.fingerprint(suite.stack), steps=rows, green=green, tested=ran,
                 waited=round(spent["waited"] + job.queued, 2), testing=spent["testing"])


def unmoved(job: Job, before: dict) -> dict:
    """gh again after the steps: a PR retargeted or pushed to meanwhile was not the one tested."""
    now = ask(job.root, job.url)
    changed = [field for field in ("baseRefName", "headRefOid", "state") if now[field] != before[field]]
    if changed:
        raise Stop(2, f"{job.url} changed during the run ({', '.join(changed)}): run land again")
    return now


def judge(job: Job, merge: Merge) -> int:
    if merge.head != merge.pr["headRefOid"]:
        raise Stop(2, f"the fetched head {merge.head[:12]} is not what gh reports ({merge.pr['headRefOid'][:12]}): the branch moved, run it again")
    tree, conflicts = merged_tree(merge.store, merge.base, merge.head)
    if tree is None:
        return conflicted(job, merge, conflicts)
    found = tried(job, merge, tree)
    draft = unmoved(job, merge.pr)["isDraft"]
    verdict = {**found, "holds": holds(changes_of(merge.store, merge.base, merge.head), draft=draft)}
    keep(job, verdict)
    return report(job, verdict)


def current(job: Job) -> dict:
    """What gh says now. An older green verdict is revoked, whatever it says next."""
    try:
        pr = ask(job.root, job.url)
    except Stop:
        revoke(job.path)
        raise
    if pr["state"] == "MERGED":
        return pr  # settling reads the verdict and keeps it
    revoke(job.path)
    if pr["state"] != "OPEN":
        raise Stop(2, f"{job.url} is {pr['state']}, not open")
    return pr


def compared(job: Job, pr: dict, verdict: dict) -> dict:
    """The verdict with whether the merge commit holds the tree that was tested; recorded once, with one row."""
    if "tree_matches" in verdict:
        return verdict
    store = fleet_store.ensure_store(job.root, job.agent)
    commit = (pr["mergeCommit"] or {}).get("oid", "")
    found = commit_tree_on_github(store, github_remote(store, job.slug), commit)
    verdict = {**verdict, "merge_commit": commit, "tree_matches": found == verdict["tree"]}
    keep(job, verdict)
    return verdict


def settle(job: Job, pr: dict) -> int:
    verdict = read(job.path) or {}
    if not verdict.get("tree") or (verdict.get("url"), verdict.get("head")) != (job.url, pr["headRefOid"]):
        print(f"{job.url} is merged, and nobody tested it: no verdict for head {pr['headRefOid'][:12]}")
        return 1
    if not compared(job, pr, verdict)["tree_matches"]:
        print(f"{job.url}: the base moved during the run: check the base as it is now")
        return 1
    print(f"{job.url}: merged as tested{'' if verdict['green'] else ', but the verdict was not green'}")
    return 0


def run(job: Job) -> int:
    with one_at_a_time(job.path.with_name(job.path.stem.rsplit("-", 1)[0]), job.arrived) as queued:
        job = job._replace(queued=queued)
        pr = current(job)
        if pr["state"] == "MERGED":
            return settle(job, pr)
        base = load_fleet(job.root).get("base", "main")
        if pr["baseRefName"] != base:  # its definition would judge it, and GitHub lets a PR be retargeted after
            raise Stop(2, f"{job.url} targets {pr['baseRefName']}, not the fleet's base {base}: land judges only a merge into {base}")
        store = fleet_store.ensure_store(job.root, job.agent)
        with fetched(store, github_remote(store, job.slug), pr) as shas:
            return judge(job, Merge(store, pr, *shas))


def job_of(root: Path, found: re.Match) -> Job:
    slug, number = f"{found[1]}/{found[2]}".lower(), int(found[3])
    url, path = f"https://github.com/{slug}/pull/{number}", land_dir(root) / f"{found[2].lower()}-{number}.json"
    try:
        agent = next((a for a in load_fleet(root)["agents"] if source_slug(a) == slug), None)
        if not agent:
            raise Stop(2, f"no agent in fleet.json works on github.com/{slug}: land checks only the fleet's own repositories")
    except BaseException:  # nothing was asked yet, so nothing older stays green
        if (read(path) or {}).get("url") == url:  # the file name has no owner: another's verdict is not this PR's
            revoke(path)
        raise
    return Job(root, url, slug, number, agent, path, time.time_ns())


def land(root: Path, args: list[str]) -> int:
    found = PR.fullmatch(args[0]) if len(args) == 1 else None
    if not found:
        print("usage: fleet.py land https://github.com/<owner>/<repo>/pull/<number>")
        return 2
    try:
        return run(job_of(root, found))
    except Stop as stop:
        print(stop)
        return stop.code
    except Exception as exc:  # noqa: BLE001 - fail closed: the verdict was revoked before anything could break
        print(f"land could not run: {type(exc).__name__}: {exc}")
        return 2
