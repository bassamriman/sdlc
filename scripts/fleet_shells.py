"""The background shells a session left running. Claude Code gives each shell a process group of its own, led by a direct
child of the session's process. The groups and who is in them are read while the session lives; after it stopped, a group is
ended only while one of those processes is still in it, started when it was. Nothing is matched by name."""
from __future__ import annotations

import contextlib
import os
import signal
import time
from pathlib import Path

from fleet_delivery import probe
from fleet_sessions import alive, session_row

TERM_WAIT = 5  # seconds a shell has to end by itself

Groups = dict  # group id -> {(pid, start time)}


def table() -> dict[int, tuple[int, int, str]] | None:
    """pid -> (parent, group, start time) of every process; None when the list cannot be read."""
    found = {}
    for line in (probe(["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "pgid=", "-o", "lstart="]) or "").splitlines():
        with contextlib.suppress(ValueError):
            pid, parent, group, started = line.split(None, 3)
            found[int(pid)] = (int(parent), int(group), started.strip())
    return found or None


def members(procs: dict, group: int) -> set[tuple[int, str]]:
    return {(pid, started) for pid, (_, its, started) in procs.items() if its == group}


def of_session(session: int) -> Groups | None:
    """The groups of the session's shells, never the caller's own; None when nothing can be told of this session."""
    procs = table()
    if not procs or session <= 1 or session not in procs:
        return None
    ours = {0, 1, os.getpgrp(), procs[session][1]}
    leaders = {pid for pid, (parent, group, _) in procs.items() if parent == session and pid == group} - ours
    return {group: members(procs, group) for group in leaders}


def still(groups: Groups) -> tuple[list[int], list[int]] | None:
    """(groups proven to be the recorded ones, groups with processes that cannot be proven); None with no process list."""
    procs = table()
    if procs is None:
        return None
    now = {group: members(procs, group) for group in groups}
    return ([g for g in groups if now[g] & groups[g]], [g for g in groups if now[g] and not now[g] & groups[g]])


def signal_groups(groups: list[int], number: int) -> None:
    for group in groups:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(group, number)


def end(groups: Groups) -> tuple[list[int], list[int]]:
    """(ended, left): asked to end, then killed. Who is in a group is asked again before each signal."""
    found = still(groups)
    if found is None:
        return [], sorted(groups)
    ours, unproven = found
    signal_groups(ours, signal.SIGTERM)
    deadline = time.monotonic() + TERM_WAIT
    running = ours
    while running and time.monotonic() < deadline:
        time.sleep(0.1)
        running = (still({g: groups[g] for g in ours}) or ([], []))[0]
    signal_groups(running, signal.SIGKILL)
    return sorted(ours), sorted(unproven)


def of_agent(root: Path, name: str) -> Groups | str:
    """The session's shells, read while it lives; a sentence when they cannot be told."""
    row = session_row(root, name) or {}
    if not alive(row):
        return "its session has no process, so shells it may have left cannot be told apart; none were ended"
    found = of_session(int(row["pid"]))
    return "the process list could not show its session, so none of its shells were ended" if found is None else found


def report(found: Groups | str) -> str:
    """End them, and say which were ended and which are left."""
    if isinstance(found, str):
        return found
    ended, left = end(found)
    said = [f"ended {', '.join(map(str, ended))}" if ended else "none running"]
    if left:
        said.append(f"left {', '.join(map(str, left))}: not provably the session's")
    return f"process groups of its shells: {'; '.join(said)}"
