"""Disk as a gate and a metric: what a fleet uses, the free space below which nothing is launched (fleet.json
limits.free_gb, default 20), the fleet's own cap (limits.disk_gb), and the rows telemetry keeps. It also shows what the
fleet's sessions hold in Claude Code's folder (job folders, session records); nothing there is ever deleted."""
from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

import bus
import record
import test_leftovers
from fleet_clean import human
from fleet_core import _load, _store, parked, repo_dir, sessions_file, standing_names
from fleet_deps import unused_keys
from fleet_sessions import jobs_dir, listed_sessions
from fleet_state import agent_saved

GB = 1024 ** 3
FREE_GB = 20
WARN_FACTOR = 1.5  # the owner hears about it while there is still room to act
DU_SECONDS = 15  # past this a sum is said to be "at least"
NAMED_SECONDS = 3  # naming the largest, inside a refusal or a warning
PASS_SECONDS = 3  # one look at the job folders: the watcher must not be late
LOOK_EVERY = 15 * 60
HEAVY_BYTES = 2 * GB
SHARED_PARTS = ("repos", "deps", "cache")
clock, now = time.monotonic, time.time


class Size(NamedTuple):
    bytes: int = 0
    complete: bool = True

    def text(self) -> str:
        return human(self.bytes) if self.complete else f"at least {human(self.bytes)}"


def summed(sizes) -> Size:
    sizes = list(sizes)
    return Size(sum(s.bytes for s in sizes), all(s.complete for s in sizes))


def walk(path: Path, seen: set, skip: set | frozenset = frozenset(), deadline: float | None = None) -> tuple[int, bool]:
    """(bytes the tree or file occupies, whether all of it was read before the deadline). Each hard-linked file counts
    once; folders in skip are not walked; what vanishes or cannot be read while walking is left out."""
    total, stack = 0, [str(path)]

    def late() -> bool:
        return deadline is not None and clock() >= deadline

    def count(info) -> int:
        if (info.st_dev, info.st_ino) in seen:
            return 0
        seen.add((info.st_dev, info.st_ino))
        return info.st_blocks * 512

    while stack:
        if late():
            return total, False
        folder = stack.pop()
        try:
            with os.scandir(folder) as entries:
                for index, entry in enumerate(entries):
                    if index % 512 == 511 and late():
                        return total, False
                    if entry.path in skip:
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        stack.append(entry.path)
                    else:
                        total += count(info)
        except NotADirectoryError:
            try:
                total += count(os.lstat(folder))
            except OSError:
                continue
        except OSError:
            continue
    return total, True


def allocated(path: Path, seen: set, skip: set | frozenset = frozenset()) -> int:
    """Bytes the tree occupies, each hard-linked file once; folders in skip are not walked."""
    return walk(path, seen, skip)[0]


def measure(paths, seen: set, deadline: float | None, skip: set | frozenset = frozenset()) -> Size:
    return summed(Size(*walk(p, seen, skip, deadline)) for p in paths)


def shared_copies(repo: Path) -> list[Path]:
    """Dependency folders in a workspace that came from a fleet install: copy-on-write, so they take no space of their own."""
    return [m.parent for pattern in ("*/.sdlc-deps-key", "*/*/.sdlc-deps-key") for m in repo.glob(pattern)]


def fleet_of(root: Path) -> dict:
    return _load(root / ".sdlc" / "fleet.json", {"name": root.name, "agents": []})


class Sessions(NamedTuple):
    jobs: dict  # fleet name of a session -> its job folders
    records: dict  # fleet name -> its transcripts and their folders
    other_jobs: list
    other_records: list


def claude_folders() -> tuple[Path, Path]:
    """(job folders, session records): the one place that says where Claude Code keeps them."""
    jobs = jobs_dir()
    return jobs, jobs.parent / "projects"


def inside(folder: Path) -> list[Path]:
    try:
        with os.scandir(folder) as entries:
            return sorted(Path(e.path) for e in entries)
    except OSError:
        return []


def under(cwd, root: Path) -> bool:
    """A session of the same fleet name that works elsewhere belongs to another fleet."""
    return not cwd or Path(os.path.realpath(str(cwd))).is_relative_to(os.path.realpath(root))


def slug(path: Path) -> str:
    """The name Claude Code gives the records folder of sessions started in this directory."""
    return re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(path))


def sessions(root: Path, listing: list[dict]) -> Sessions:
    """Whose each job folder and record is: by the fleet name in the job's own state record, by the session ids the listing
    and the saved sessions file give, and by the records folder of an agent's own workspace."""
    fleet = fleet_of(root)
    names = [a["name"] for a in fleet["agents"]] + [bus.ORCHESTRATOR, *standing_names(root)]
    wanted = {f"sdlc/{fleet.get('name')}/{n}": n for n in names}
    ids = {str(sid)[:8]: n for n, sid in _load(sessions_file(root), {}).items() if n in names}
    for row in listing:
        owner = wanted.get(row.get("name"))
        if owner and under(row.get("cwd"), root):
            ids.update({str(row[k])[:8]: owner for k in ("id", "sessionId") if row.get(k)})
    found = Sessions({}, {}, [], [])
    jobs, projects = claude_folders()
    for folder in inside(jobs):
        if folder.is_symlink() or not folder.is_dir():
            continue
        said = _load(folder / "state.json", {})
        said = said if isinstance(said, dict) else {}
        owner = wanted.get(said.get("name")) if under(said.get("cwd"), root) else None
        owner = owner or ids.get(folder.name)
        if owner:
            ids.update({str(said[k])[:8]: owner for k in ("sessionId", "resumeSessionId") if said.get(k)})
            found.jobs.setdefault(owner, []).append(folder)
        else:
            found.other_jobs.append(folder)
    workspaces = {slug(p): a["name"] for a in fleet["agents"] for p in (repo_dir(root, a), root / a["name"])}
    for project in inside(projects):
        for entry in inside(project):
            owner = ids.get(entry.name.removesuffix(".jsonl")[:8]) or workspaces.get(project.name)
            (found.records.setdefault(owner, []) if owner else found.other_records).append(entry)
    return found


class Used(NamedTuple):
    """What a fleet holds; job folders, records and the sessions of others are outside the fleet's own cap."""
    jobs: dict
    records: dict
    shared: dict
    workspaces: dict
    copies: dict
    other_jobs: Size
    other_records: Size


def fleet_folders(root: Path, deadline: float | None) -> tuple[dict, dict, dict]:
    """(shared parts, each agent's workspace, how many shared installs each holds): what the cap counts."""
    seen: set = set()
    shared = {part: measure([root / ".sdlc" / part], seen, deadline) for part in SHARED_PARTS}
    workspaces, copies = {}, {}
    for a in fleet_of(root)["agents"]:
        found = shared_copies(repo_dir(root, a))
        workspaces[a["name"]] = measure([root / a["name"]], seen, deadline, {str(c) for c in found})
        copies[a["name"]] = len(found)
    return shared, workspaces, copies


def used(root: Path, listing: list[dict], seconds: float) -> Used:
    """One walk under one time limit; the fleet's own sessions first, everyone else's last, and of those the records, which
    are few files, before the job folders, which can take all the time there is."""
    deadline, seen = clock() + seconds, set()
    found = sessions(root, listing)
    jobs = {n: measure(paths, seen, deadline) for n, paths in found.jobs.items()}
    records = {n: measure(paths, seen, deadline) for n, paths in found.records.items()}
    shared, workspaces, copies = fleet_folders(root, deadline)
    other_records = measure(found.other_records, seen, deadline)
    return Used(jobs, records, shared, workspaces, copies, measure(found.other_jobs, seen, deadline), other_records)


def usage(root: Path) -> tuple[dict, dict, dict, int]:
    """The fleet's own folders without a time limit, and their total: the cap and telemetry read this."""
    shared, workspaces, copies = fleet_folders(root, None)
    return shared, workspaces, copies, summed([*shared.values(), *workspaces.values()]).bytes


def du(root: Path) -> dict:
    fleet = fleet_of(root)
    all_used = used(root, listed_sessions(), DU_SECONDS)
    agents = [a["name"] for a in fleet["agents"]]
    others = [n for n in {*all_used.jobs, *all_used.records} if n not in agents]
    rows = {}
    for name in [*agents, *others]:
        parts = [all_used.jobs.get(name, Size()), all_used.records.get(name, Size()), all_used.workspaces.get(name, Size())]
        rows[name] = (summed(parts), parts)
    shared = summed(all_used.shared.values())
    fleet_total = summed([shared, *(total for total, _ in rows.values())])
    counted = summed([shared, *all_used.workspaces.values()])
    free = free_bytes(root)
    report = {name: row_json(total, parts, all_used.copies.get(name, 0)) for name, (total, parts) in
              sorted(rows.items(), key=lambda item: -item[1][0].bytes)}
    other = summed([all_used.other_jobs, all_used.other_records])
    reclaimable = {"unused_deps": measure(unused_keys(root), set(), clock() + NAMED_SECONDS).bytes,
                   "caches": all_used.shared["cache"].bytes}
    return {"report": lines(fleet, rows, shared, fleet_total, all_used, free, reclaimable),
            "agents": {n: report[n] for n in report if n in agents}, "sessions": {n: report[n] for n in report if n not in agents},
            "shared": {part: size.bytes for part, size in all_used.shared.items()},
            "total_bytes": counted.bytes, "total": counted.text(), "all_bytes": fleet_total.bytes, "all": fleet_total.text(),
            "other_sessions": {"job_bytes": all_used.other_jobs.bytes, "record_bytes": all_used.other_records.bytes, "at_least": not other.complete},
            "free": human(free) if free is not None else None, "reclaimable": reclaimable}


def row_json(total: Size, parts: list, copies: int) -> dict:
    job, rec, work = parts
    return {"bytes": work.bytes, "size": work.text(), "shared_deps_copies": copies, "job_bytes": job.bytes,
            "record_bytes": rec.bytes, "all_bytes": total.bytes, "at_least": not total.complete}


def lines(fleet: dict, rows: dict, shared: Size, total: Size, all_used: Used, free: int | None, reclaimable: dict) -> list[str]:
    """`du` as text, largest first."""
    named = [(total_.bytes, f"{name:<14}{total_.text()} = job folder {job.text()}, session record {rec.text()}"
              + (f", workspace {work.text()}" if name in all_used.workspaces else "")) for name, (total_, (job, rec, work)) in rows.items()]
    named.append((shared.bytes, f"{'shared':<14}{shared.text()} (repos, installs, caches)"))
    other = summed([all_used.other_jobs, all_used.other_records])
    room = human(free) if free is not None else "unknown space"
    head = f"fleet {fleet.get('name')}: {total.text()} in workspaces, job folders, session records and shared; {room} free"
    others = (f"other sessions: {other.text()} (job folders {all_used.other_jobs.text()}, records {all_used.other_records.text()}; "
              "not this fleet's, not in its total)")
    shown = ("job folders and session records are only shown, nothing here deletes them; fleet.py cleanup frees unused installs "
             f"({human(reclaimable['unused_deps'])}) and caches ({human(reclaimable['caches'])})")
    return [head, *(text for _, text in sorted(named, key=lambda item: -item[0])), others, shown]


def who(name: str) -> str:
    return "the orchestrator" if name == bus.ORCHESTRATOR else f"agent {name}"


def counted_users(shared: dict, workspaces: dict) -> list[tuple[Size, str]]:
    """What the cap counts, each with what the owner can do about it."""
    total = summed(shared.values())
    found = [(size, f"workspace of agent {n}: {size.text()}, `fleet.py cleanup` removes it once the agent is done and merged")
             for n, size in workspaces.items()]
    return [*found, (total, f"shared installs and caches: {total.text()}, `fleet.py cleanup` drops the unused ones")]


def every_user(all_used: Used) -> list[tuple[Size, str]]:
    jobs = [(s, f"job folder of {who(n)}: {s.text()}, delete what it no longer needs from it") for n, s in all_used.jobs.items()]
    records = [(s, f"session record of {who(n)}: {s.text()}, shown only, nothing deletes it") for n, s in all_used.records.items()]
    other = summed([all_used.other_jobs, all_used.other_records])
    return [*jobs, *records, *counted_users(all_used.shared, all_used.workspaces),
            (other, f"sessions that are not this fleet's: {other.text()}, see the job folders and records Claude Code keeps")]


def largest(users: list[tuple[Size, str]]) -> str:
    """The three largest, one per line."""
    return "".join(f"\n- {text}" for size, text in sorted(users, key=lambda u: -u[0].bytes)[:3] if size.bytes)


def free_bytes(root: Path) -> int | None:
    try:
        return shutil.disk_usage(root).free
    except OSError:
        return None


def limit(fleet: dict, key: str, default):
    """The default when unset; a value that is not a number at or above zero also reads as the default, never as no limit."""
    value = fleet.get("limits", {}).get(key, default)
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else default


def refusal(root: Path) -> str | None:
    """Why nothing may be launched now, with what takes the room and what can be freed; None when there is room. The first
    line is what the status page reads."""
    fleet, free = fleet_of(root), free_bytes(root)
    floor, cap = limit(fleet, "free_gb", FREE_GB), fleet.get("limits", {}).get("disk_gb")
    remedy = "see what can be freed with fleet.py du, fleet.py cleanup and fleet.py sweep, then launch again"
    if free is None:
        return f"launch refused: cannot read the free space under {root}"
    if free < floor * GB:
        named = largest(every_user(used(root, [], NAMED_SECONDS)))
        return f"launch refused: {human(free)} free, under the {floor} GB floor (limits.free_gb); {remedy}{named}{leftovers()}"
    if cap is None:
        return None
    shared, workspaces, _, total = usage(root)
    if total >= limit(fleet, "disk_gb", 0) * GB:
        named = largest(counted_users(shared, workspaces))
        return f"launch refused: the fleet uses {human(total)}, its cap is limits.disk_gb={cap}; {remedy}{named}"
    return None


def leftovers() -> str:
    """A second line, which the status page does not read. Named, never removed here: the folder is not the fleet's."""
    try:
        temp = tempfile.gettempdir()  # first use writes a file, which a full disk refuses
    except OSError:
        return ""
    count = len(test_leftovers.abandoned(Path(temp)))
    return f"\n{count} test folders left by killed runs are in {temp}, the next test run removes them" if count else ""


def current_folder(root: Path, name: str, folders: list) -> Path | None:
    """The job folder of the agent's present session: the saved one, else the one written last."""
    saved = str(_load(sessions_file(root), {}).get(name))[:8]

    def written(folder: Path) -> float:
        try:
            return (folder / "state.json").stat().st_mtime
        except OSError:
            return 0

    return next((f for f in folders if f.name == saved), max(folders, key=written, default=None))


def told_once(root: Path, name: str, size: Size, told: set) -> None:
    if size.bytes >= HEAVY_BYTES:
        if name not in told:
            bus.send((root, bus.ORCHESTRATOR), name, f"your job folder holds {size.text()}, over {human(HEAVY_BYTES)}: delete from your own "
                     "job folder ($CLAUDE_JOB_DIR) what you no longer need. Nothing deletes it for you.", quiet=True)
            told.add(name)
    elif size.complete:
        told.discard(name)


def tell_heavy(root: Path) -> None:
    """Now and then, tell each agent still at work whose job folder is too large; once until it fell below and rose again.
    One time limit for the whole pass, and the next pass starts with the first agent this one did not finish."""
    path = root / bus.ORCHESTRATOR / "jobs.told.json"
    state = _load(path, {})
    if 0 <= now() - state.get("at", 0) < LOOK_EVERY:
        return
    gone = parked(root)
    names = [a["name"] for a in fleet_of(root)["agents"] if a["name"] not in gone and repo_dir(root, a).exists()
             and not agent_saved(root, a).startswith("done")]
    start = names.index(state["next"]) if state.get("next") in names else 0
    names = names[start:] + names[:start]
    found, told, unfinished = sessions(root, []), set(state.get("told", [])), None
    deadline = clock() + PASS_SECONDS
    for index, name in enumerate(names):
        if clock() >= deadline:
            unfinished = name
            break
        folder = current_folder(root, name, found.jobs.get(name, []))
        if folder is None:
            continue
        size = Size(*walk(folder, set(), deadline=deadline))
        told_once(root, name, size, told)
        if not size.complete:  # one that had the whole pass to itself does not start the next one too
            unfinished = name if index else (names[1:] or [None])[0]
            break
    _store(path, {"at": now(), "told": sorted(told), "next": unfinished})


def warning(root: Path) -> str | None:
    """Said once when free space nears the floor; said again only after it recovered and fell again. The watcher asks on
    every tick, so this is also where the job folders are looked at."""
    tell_heavy(root)
    fleet, free = fleet_of(root), free_bytes(root)
    marker = root / bus.ORCHESTRATOR / "disk.warned"
    floor = limit(fleet, "free_gb", FREE_GB)
    if free is None or free >= floor * WARN_FACTOR * GB:
        marker.unlink(missing_ok=True)
        return None
    if marker.exists():
        return None
    marker.parent.mkdir(exist_ok=True)
    marker.write_text(str(free))
    named = largest(every_user(used(root, [], NAMED_SECONDS)))
    return f"disk is getting tight: {human(free)} free, launches stop under {floor} GB; fleet.py du shows what the fleet uses.{named}"


def log_usage(root: Path) -> None:
    """One row per agent, only when somebody keeps them, and only of a size read to the end."""
    if not record.enabled():
        return
    fleet = fleet_of(root)
    for name, size in fleet_folders(root, clock() + DU_SECONDS)[1].items():
        if size.complete:
            record.append({"kind": "disk", "epic": fleet.get("name"), "agent": name, "bytes": size.bytes})


def log_freed(root: Path, agent: str | None, size: int, what: str) -> None:
    record.append({"kind": "freed", "epic": fleet_of(root).get("name"), "agent": agent, "bytes": size, "what": what})
