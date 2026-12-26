"""Rows about the loop itself: gate decisions, session deaths, classifier denials, wakes, check runs. Every row names its agent and epic
(record.identity), and carries no command text, file content or message body."""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import time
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


# The documented StopFailure values that say the account, not the turn, is the trouble: every session on it fails alike.
ACCOUNT = ("rate_limit", "authentication_failed", "oauth_org_not_allowed", "account_on_hold", "billing_error", "cloud_credential_error")
TRY_EVERY = 720  # seconds
SAME_OUTAGE = 1800  # a failure this soon after a recovery is not told again
# Seen in a usage limit's rendered text. Any other wording means no time is known, and one is tried every TRY_EVERY.
RESETS = re.compile(r"resets (\d{1,2})(?::(\d\d))? ?(am|pm) \(([A-Za-z_]+(?:/[A-Za-z_]+)+)\)")


def named_time(text: str, now: float) -> float | None:
    """The next time of day the text names as the reset; None when it names none."""
    found = RESETS.search(text)
    if not found:
        return None
    hour, minute, half, zone = found.groups()
    try:
        import zoneinfo

        local = dt.datetime.fromtimestamp(now, zoneinfo.ZoneInfo(zone))
        at = local.replace(hour=int(hour) % 12 + (12 if half == "pm" else 0), minute=int(minute or 0), second=0, microsecond=0)
    except (ImportError, KeyError, ValueError):
        return None
    return (at if at > local else at + dt.timedelta(days=1)).timestamp()


def pause_file(root: Path) -> Path:
    return root / "orchestrator" / "pause.json"


def pause_state(root: Path) -> dict:
    try:
        found = json.loads(pause_file(root).read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


@contextlib.contextmanager
def pause_edit(root: Path):
    """The pause as a dict to change; several dying sessions write it at once, so under a lock and swapped in whole."""
    path = pause_file(root)
    path.parent.mkdir(exist_ok=True)
    with path.with_suffix(".lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        state = pause_state(root)
        yield state
        tmp = path.with_suffix(f".{os.getpid()}")
        tmp.write_text(json.dumps(state))
        os.replace(tmp, path)


def paused(root: Path) -> dict | None:
    state = pause_state(root)
    return state if state.get("died") else None


def account_death(event: dict) -> None:
    """A fleet session's turn ended on the account: pause the fleet. Only the error's kind and times are kept."""
    root, error = os.environ.get("SDLC_FLEET_ROOT"), event.get("error")
    if not root or error not in ACCOUNT or event.get("agent_id"):
        return
    name = os.environ.get("SDLC_AGENT_NAME") or "orchestrator"
    now = time.time()
    said = f"{event.get('error_details', '')} {event.get('last_assistant_message', '')}"
    named = named_time(said, now)
    with contextlib.suppress(OSError), pause_edit(Path(root)) as state:
        if not state.get("died") and now - state.get("recovered", 0) > SAME_OUTAGE:
            state.clear()
            state["since"] = now
        died = {**state.get("died", {}), name: now}
        state.update(died=died, error=error, next=named + 120 if named else now + TRY_EVERY)


def lifecycle(event: dict) -> dict | None:
    """The row for a session event no tool hook sees: an API error that ended the turn, a session end, an auto-mode denial."""
    name = event.get("hook_event_name")
    if name == "StopFailure":
        account_death(event)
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
