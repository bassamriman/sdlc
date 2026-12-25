"""Rows about the loop itself: gate decisions, session deaths, classifier denials, wakes, check runs. Every row names its agent and epic
(record.identity), and carries no command text, file content or message body."""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from pathlib import Path

import record

REASON_MAX, TOP = 160, 15


def row(kind: str, cwd: str | None, **fields) -> None:
    """Never raises: a log that cannot be written must not change what a gate or a wake does."""
    try:
        record.append({"kind": kind, "cwd": os.path.basename(cwd or os.getcwd()), **record.fleet_identity(), **fields})
    except Exception:
        pass


PATH = re.compile(r"(?<![\w.*])(?:~?/)[^\s:;,)]+")


def short(reason: str) -> str:
    """The first line with what a gate quotes from the command removed: isolate puts the path after a colon, a crash puts it in brackets."""
    line = next(iter(reason.strip().splitlines()), "")
    if line.startswith("sdlc fleet: "):
        line = "sdlc fleet: " + line[len("sdlc fleet: "):].split(": ", 1)[0]
    line = re.sub(r"could not run \(.*", "could not run", line)
    return PATH.sub("<path>", line)[:REASON_MAX]


def decision(hook: str, outcome: tuple[str, str], cwd: str | None) -> None:
    row("decision", cwd, hook=hook, decision=outcome[0], reason=short(outcome[1]))


CLASSIFIER = (("could not evaluate this action", "no-verdict"), ("classifier unavailable", "unavailable"))
POLICY = re.compile(r"\[([A-Z][\w &/-]+)\]")


def classify_denial(reason: str) -> tuple[str, str]:
    """(verdict, no-verdict or unavailable; the policy the classifier named, if any)."""
    lowered = reason.lower()
    found = next((outcome for phrase, outcome in CLASSIFIER if phrase in lowered), "verdict")
    policy = POLICY.search(reason)
    return found, policy.group(1) if policy and found == "verdict" else ""


def lifecycle(event: dict) -> dict | None:
    """The row for a session event no tool hook sees: an API error that ended the turn, a session end, an auto-mode denial."""
    name = event.get("hook_event_name")
    if name == "StopFailure":
        helper = event.get("agent_id")  # a helper agent's death is not the fleet session's; the session id is in every row
        return {"kind": "death", "error": short(str(event.get("error", "unknown"))), **({"agent_id": str(helper)[:REASON_MAX]} if helper else {})}
    if name == "SessionEnd":
        return {"kind": "session_end", "reason": short(str(event.get("reason", "other")))}
    if name != "PermissionDenied":
        return None
    outcome, policy = classify_denial(str(event.get("reason", "")))
    command = str((event.get("tool_input") or {}).get("command", ""))
    return {"kind": "denial", "tool": event.get("tool_name"), "sig": record.signature(command) or "", "outcome": outcome, "policy": policy}


def wake(root: Path, name: str, result: str) -> None:
    """The row names the woken agent, not whoever sent the wake."""
    try:
        epic = json.loads((root / ".sdlc" / "fleet.json").read_text())["name"]
    except (OSError, ValueError, KeyError):
        epic = None
    row("wake", None, agent=name, epic=epic, result=result)


def check(cwd: str, result: dict) -> None:
    """result: the definition hash, each step's verdict and whether the run was green."""
    row("check", cwd, **result)


def summarise(rows: list) -> dict:
    """What the loop did to its sessions: gate answers, losses, refusals, wakes and check runs."""
    of = lambda kind: [r for r in rows if r["kind"] == kind]
    checks = of("check")
    return {
        "decisions": Counter(f"{r.get('hook')}: {r.get('decision')}: {r.get('reason')}" for r in of("decision")).most_common(TOP),
        "deaths": Counter(str(r.get("error")) for r in of("death")).most_common(TOP),
        "denials": Counter(f"{r.get('outcome')}: {r.get('policy') or r.get('sig')}" for r in of("denial")).most_common(TOP),
        "wakes": Counter(str(r.get("result")) for r in of("wake")).most_common(TOP),
        "checks": {"green": sum(1 for r in checks if r.get("green")), "red": sum(1 for r in checks if not r.get("green")),
                   "definitions": len({r.get("definition") for r in checks})},
    }
