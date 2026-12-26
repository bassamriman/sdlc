"""fleet.json, checked at every load: each mistake is one line naming the agent, the key and the value."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import gates

AGENT_NAME = re.compile(r"[\w-][\w.-]*")  # a name is a folder under the root: never ".", ".." or a path


PERMISSION_MODES = {"auto", "acceptEdits", "manual", "dontAsk", "plan"}  # never bypassPermissions: the classifier is the safety net for unattended agents


DOWNGRADED = "bypassPermissions"  # a real mode the fleet never passes through: it launches as auto


class BadFleet(SystemExit, ValueError):
    """fleet.json is refused: a command ends with the lines, and a loop that outlives bad input still does."""


PHASES = ("start", "merge")


FLEET_FOLDERS = ("orchestrator", "resources")  # beside the agents' own, under the fleet root

NAMED = (lambda v: isinstance(v, str) and bool(v.strip()) and "\0" not in v, "must be a string that is not empty, with no null character")
TEXT = (lambda v: isinstance(v, str), "must be a string")
OPTIONAL_TEXT = (lambda v: v is None or isinstance(v, str), "must be a string")
FLAG = (lambda v: isinstance(v, bool), "must be true or false")
OBJECT = (lambda v: isinstance(v, dict), "must be an object")
LIST = (lambda v: isinstance(v, list), "must be a list")
TEXTS = (lambda v: isinstance(v, list) and all(isinstance(i, str) for i in v), "must be a list of strings")
AT_LEAST_ZERO = (lambda v: type(v) in (int, float) and v >= 0, "must be a number, zero or more")
MODE = (lambda v: v in (None, "") or (isinstance(v, str) and v in PERMISSION_MODES), "is not a permission mode")

TOP_KEYS = {
    "name": NAMED, "base": NAMED, "model": OPTIONAL_TEXT, "effort": OPTIONAL_TEXT, "permission_mode": MODE, "plugin_dir": OPTIONAL_TEXT,
    "agents": LIST, "standing": LIST, "autopilot": FLAG, "env": OBJECT, "limits": OBJECT, "resources": TEXTS, "shared": TEXTS, "clean": TEXTS,
    "deps": (lambda v: v is False or (isinstance(v, list) and all(isinstance(i, dict) for i in v)), "must be false or a list of objects"),
    "gates": (lambda v: v == "strict" or isinstance(v, dict), 'must be "strict" or an object'),
    "merge_by": (lambda v: v in (None, "agent", "orchestrator"), 'must be "agent" or "orchestrator"'),
    "workspace": (lambda v: v in (None, "worktree", "clone"), 'must be "worktree" or "clone"'),
    "check_slots": (lambda v: v is None or (type(v) is int and v > 0), "must be a positive whole number"),
    "unread_restart_seconds": AT_LEAST_ZERO, "restart_cooldown_seconds": AT_LEAST_ZERO,
    "stuck_seconds": AT_LEAST_ZERO, "step_wait_seconds": AT_LEAST_ZERO,
}

AGENT_KEYS = {"name": NAMED, "repo": NAMED, "path": NAMED, "branch": NAMED, "brief": TEXT, "model": OPTIONAL_TEXT,
              "effort": OPTIONAL_TEXT, "permission_mode": MODE, "depends": LIST}

UNSET_OR_AT_LEAST_ZERO = (lambda v: v is None or AT_LEAST_ZERO[0](v), AT_LEAST_ZERO[1])  # null is the default, as before

LIMIT_KEYS = {"free_gb": UNSET_OR_AT_LEAST_ZERO, "disk_gb": UNSET_OR_AT_LEAST_ZERO}

DEPEND_KEYS = {"on": NAMED, "phase": (lambda v: v in PHASES, 'must be "start" or "merge"')}


class Findings:
    """What a check of the file found: mistakes refuse it, unknown keys only warn."""

    def __init__(self) -> None:
        self.mistakes: list[str] = []
        self.unknown: list[str] = []

    def keys(self, found: dict, known: dict, at: tuple[str, str] = ("", "")) -> None:
        where, prefix = at
        for key, value in found.items():
            if key not in known:
                self.unknown.append(f"fleet.json: {where}unknown key {prefix + key!r}, ignored")
            elif key == "permission_mode" and value == DOWNGRADED:
                self.unknown.append(f"fleet.json: {where}permission_mode {value!r} is never used; the session starts in auto")
            elif not known[key][0](value):
                self.mistakes.append(f"fleet.json: {where}{prefix}{key} {value!r} {known[key][1]}")


def deps_mistakes(specs) -> list[str]:
    """"shared" copies one install to every agent, so only true and false are answers."""
    found = [s for s in specs if isinstance(s, dict) and "shared" in s] if isinstance(specs, list) else []
    return [f"fleet.json: deps.shared {s['shared']!r} {FLAG[1]}" for s in found if not FLAG[0](s["shared"])]


def gate_mistakes(chosen) -> list[str]:
    if not isinstance(chosen, dict):
        return []
    lines = [f"fleet.json: gates: there is no gate {k!r} (value {v!r})" for k, v in chosen.items() if k not in gates.VALUES]
    return lines + [f"fleet.json: gates.{k} {v!r} must be one of {sorted(gates.VALUES[k])}" for k, v in chosen.items()
                    if k in gates.VALUES and not (isinstance(v, str) and v in gates.VALUES[k])]


def source_identity(source: str) -> str:
    """One repository however it is spelled: a GitHub address by its owner and name, a local path resolved."""
    trimmed = source.rstrip("/").removesuffix(".git")
    if found := re.search(r"github\.com[:/]+([^/]+/[^/]+)$", trimmed):
        return found.group(1).lower()
    local = trimmed.startswith(("/", "~", ".")) and "\0" not in trimmed
    return os.path.realpath(os.path.expanduser(trimmed)) if local else trimmed


def followable(agent: dict, where: str, report: Findings) -> list[dict]:
    """The depends entries that name an agent; each other one is a mistake."""
    depends = agent.get("depends", [])
    found = []
    for entry in depends if isinstance(depends, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("on"), str):
            report.mistakes.append(f'fleet.json: {where}depends entry {entry!r} must be an object with "on": "<agent>"')
            continue
        report.keys(entry, DEPEND_KEYS, (where, "depends."))
        found.append(entry)
    return found


def taken(agent: dict, held: dict, where: str) -> list[str]:
    """One line for a name, or a branch of one repository, an earlier agent already has; `held` remembers who has what."""
    name, lines = str(agent.get("name", "")), []
    if ("name", name) in held:
        lines.append(f"fleet.json: {where}name {name!r} is used by two agents")
    held.setdefault(("name", name), name)
    source, branch = agent.get("repo") or agent.get("path"), agent.get("branch")
    if isinstance(source, str) and isinstance(branch, str):
        first = held.setdefault((source_identity(source), branch), name)
        if first != name:
            lines.append(f"fleet.json: {where}branch {branch!r} is already the branch of agent {first} in the same repository")
    return lines


def agent_mistakes(agents: list, report: Findings) -> dict[str, list[dict]]:
    """Check every agent by itself and against the ones before it; returns who depends on whom."""
    held: dict = {}
    graph: dict[str, list[dict]] = {}
    for at, agent in enumerate(agents):
        if not isinstance(agent, dict):
            report.mistakes.append(f"fleet.json: agents[{at}] {agent!r} must be an object")
            continue
        name = str(agent.get("name", ""))
        where = f"agent {name}: " if name else f"agents[{at}]: "
        report.keys(agent, AGENT_KEYS, (where, ""))
        if not AGENT_NAME.fullmatch(name):
            report.mistakes.append(f"fleet.json: agent name {agent.get('name')!r} may contain only letters, digits, '.', '_' and '-', and may not start with '.'")
        report.mistakes += taken(agent, held, where)
        graph[name] = followable(agent, where, report)
    for name, entries in graph.items():
        report.mistakes += [f"fleet.json: agent {name}: depends.on {e['on']!r}: there is no such agent" for e in entries if e["on"] not in graph]
    return graph


def waits_of(graph: dict[str, list[dict]]) -> dict:
    """Each agent has two steps: its PR opens, after the start dependencies' PRs; it lands, after its own PR and the merge
    dependencies landed. Building on one that lands after you is therefore fine."""
    waits: dict = {(n, step): [] for n in graph for step in ("open", "landed")}
    for name, entries in graph.items():
        waits[name, "landed"].append((name, "open"))
        for entry in (e for e in entries if e["on"] in graph):
            step = "landed" if entry.get("phase") == "merge" else "open"
            waits[name, step].append((entry["on"], step))
    return waits


def circle(graph: dict[str, list[dict]]) -> list[str] | None:
    """Agents that wait on each other for ever."""
    waits = waits_of(graph)
    trail: list = []
    seen: set = set()

    def walk(node) -> list | None:
        if node in trail:
            return trail[trail.index(node):] + [node]
        if node in seen:
            return None
        trail.append(node)
        found = next((f for after in waits[node] if (f := walk(after))), None)
        trail.pop()
        seen.add(node)
        return found

    found = next((f for node in waits if (f := walk(node))), None)
    return [n for n, _ in found] if found else None


def required_mistakes(fleet: dict) -> list[str]:
    """What init cannot work without, and names it does not give out; a file already in use is not refused for them."""
    lines = []
    listed = fleet.get("standing")
    standing = [s.get("name") for s in listed if isinstance(s, dict)] if isinstance(listed, list) else []  # each has a folder too
    taken_names = {str(n).casefold() for n in (*FLEET_FOLDERS, *standing)}  # a disk may ignore case
    for agent in (a for a in fleet.get("agents", []) if isinstance(a, dict)):
        who = f"fleet.json: agent {agent.get('name')}: "
        if str(agent.get("name", "")).casefold() in taken_names:
            lines.append(f"fleet.json: agent name {agent['name']!r} is taken by a folder of the fleet")
        lines += [] if agent.get("repo") or agent.get("path") else [who + 'neither "repo" nor "path" is given']
        lines += [] if agent.get("branch") else [who + '"branch" is missing']
    return lines


def mistakes_in(fleet) -> tuple[list[str], list[str]]:
    """(one line per mistake, one per unknown key)."""
    if not isinstance(fleet, dict):
        return ["fleet.json: the file must hold one object"], []
    report = Findings()
    report.mistakes += [f'fleet.json: "{key}" is missing' for key in ("name", "agents") if key not in fleet]  # every step reads both
    report.keys(fleet, TOP_KEYS)
    if isinstance(limits := fleet.get("limits"), dict):
        report.keys(limits, LIMIT_KEYS, ("", "limits."))
    report.mistakes += gate_mistakes(fleet.get("gates")) + deps_mistakes(fleet.get("deps"))
    agents = fleet.get("agents", [])
    if found := circle(agent_mistakes(agents if isinstance(agents, list) else [], report)):
        report.mistakes.append(f"fleet.json: a circle of dependencies: {' -> '.join(found)}")
    return report.mistakes, report.unknown


_warned: set = set()


def checked(fleet: dict, *, new: bool = False) -> dict:
    """The fleet, or BadFleet listing every mistake; new: also what init needs to create it."""
    mistakes, unknown = mistakes_in(fleet)
    if new and isinstance(fleet, dict) and isinstance(fleet.get("agents", []), list):
        mistakes += required_mistakes(fleet)
    for line in (u for u in unknown if u not in _warned):
        _warned.add(line)
        print(line, file=sys.stderr)
    if mistakes:
        raise BadFleet("\n".join(mistakes))
    return fleet


def read_definition(file: Path, *, new: bool = False) -> dict:
    """A missing file raises FileNotFoundError: no fleet is not a bad fleet."""
    try:
        fleet = json.loads(file.read_text())
    except ValueError as error:
        raise BadFleet(f"fleet.json: {file} is not JSON: {error}") from error
    return checked(fleet, new=new)




