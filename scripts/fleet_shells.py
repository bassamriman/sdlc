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
    """pid -> (parent, group, start time) of every process still running; None when the list cannot be read. One that
    ended and only waits to be collected is not running."""
    found = {}
    for line in (probe(["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "pgid=", "-o", "stat=", "-o", "lstart="]) or "").splitlines():
        with contextlib.suppress(ValueError):
            pid, parent, group, state, started = line.split(None, 4)
            if not state.startswith("Z"):
                found[int(pid)] = (int(parent), int(group), started.strip())
    return found or None


def members(procs: dict, group: int) -> set[tuple[int, str]]:
    return {(pid, started) for pid, (_, its, started) in procs.items() if its == group}


def commands() -> dict[int, str] | None:
    lines = (probe(["ps", "-A", "-o", "pid=", "-o", "command="]) or "").splitlines()
    return {int(p): c for p, _, c in (line.strip().partition(" ") for line in lines) if p.isdigit()} or None


def is_claude(command: str) -> bool:
    """The program, or the script an interpreter runs, is Claude Code; a path under .claude is not."""
    parts = [part for word in command.split()[:2] for part in word.split("/")]
    return any(part == "claude" or part.startswith("claude-code") for part in parts)


def descendants(procs: dict, root: int) -> set[int]:
    found, grown = set(), {root}
    while grown:
        grown = {pid for pid, (parent, _, _) in procs.items() if parent in grown} - found - {root}
        found |= grown
    return found


def of_session(session: int) -> Groups | None:
    """The groups of the session's shells, never the caller's own; None when nothing can be told of this session. A group
    holding a claude process, or one that does not descend from the session, is recorded with nobody, so it is left."""
    procs, said = table(), commands()
    if not procs or said is None or session <= 1 or session not in procs:
        return None
    ours = {0, 1, os.getpgrp(), procs[session][1]}
    leaders = {pid for pid, (parent, group, _) in procs.items() if parent == session and pid == group} - ours
    below = descendants(procs, session)

    def ours_alone(found: set) -> bool:
        return all(pid in below and not is_claude(said.get(pid, "")) for pid, _ in found)

    return {group: found if ours_alone(found := members(procs, group)) else set() for group in leaders}


def still(groups: Groups) -> tuple[list[int], list[int]] | None:
    """(groups proven to be the recorded ones, groups with processes that cannot be proven); None with no process list."""
    procs, said = table(), commands()
    if procs is None or said is None:
        return None
    now = {group: members(procs, group) for group in groups}
    proven = [g for g in groups if now[g] & groups[g] and not any(is_claude(said.get(pid, "")) for pid, _ in now[g])]
    return (proven, [g for g in groups if now[g] and g not in proven])


def signal_groups(groups: list[int], number: int) -> None:
    for group in groups:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(group, number)


def wait_for(groups: Groups, seconds: float) -> list[int]:
    """The proven groups still running after at most `seconds`; a list that cannot be read proves nothing ended."""
    deadline = time.monotonic() + seconds
    running = list(groups)
    while running and time.monotonic() < deadline:
        time.sleep(0.1)
        if (seen := still(groups)) is not None:
            running = seen[0]
    return running


def end(groups: Groups) -> tuple[list[int], list[int]]:
    """(ended, left): asked to end, then killed. Who is in a group is asked again before each signal, and only a group
    that then has nobody in it is called ended."""
    found = still(groups)
    if found is None:
        return [], sorted(groups)
    ours, unproven = found
    signal_groups(ours, signal.SIGTERM)
    running = wait_for({g: groups[g] for g in ours}, TERM_WAIT)
    proven = still({g: groups[g] for g in running})  # the wait may have ended without one look
    signal_groups(proven[0] if proven else [], signal.SIGKILL)
    wait_for({g: groups[g] for g in running}, TERM_WAIT)
    procs = table()
    ended = [] if procs is None else [g for g in ours if not members(procs, g)]
    return sorted(ended), sorted({*unproven, *ours} - set(ended))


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
    said = [f"ended {', '.join(map(str, ended))}"] if ended else []
    if left:
        said.append(f"left {', '.join(map(str, left))}: not provably the session's, or not seen to end")
    said = said or ["none running"]
    return f"process groups of its shells: {'; '.join(said)}"
