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
    delay = (at if at > local else at + dt.timedelta(days=1)).timestamp() - now
    return None if delay > 23 * 3600 else now + delay  # a time just passed reads as almost a day away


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


SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def own_session(root: Path, name: str, sid: str) -> bool:
    """The death is this fleet's session: a listed name and, once known, its own id. A claude started from an agent's shell
    inherits the environment, not the id."""
    try:
        fleet = json.loads((root / ".sdlc" / "fleet.json").read_text())
        listed = [a["name"] for a in fleet["agents"]] + ["orchestrator"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    try:
        known = json.loads((root / "orchestrator" / "sessions.json").read_text()).get(name)
    except (OSError, ValueError, AttributeError):
        known = None
    return name in listed and (sid == known if known else SESSION_ID.fullmatch(sid) is not None)


def account_death(event: dict) -> None:
    """A fleet session's turn ended on the account: pause the fleet. Only the error's kind and times are kept."""
    root, error = os.environ.get("SDLC_FLEET_ROOT"), event.get("error")
    if not root or error not in ACCOUNT or event.get("agent_id"):
        return
    name = os.environ.get("SDLC_AGENT_NAME") or "orchestrator"
    if not own_session(Path(root), name, str(event.get("session_id"))):
        return
    now = time.time()
    said = f"{event.get('error_details', '')} {event.get('last_assistant_message', '')}"
    named = named_time(said, now)
    with contextlib.suppress(OSError), pause_edit(Path(root)) as state:
        if not state.get("died") and (error != state.get("error") or now - state.get("recovered", 0) > SAME_OUTAGE):
            state.clear()
            state["since"] = now
        died = {**state.get("died", {}), name: now}
        state.update(died=died, error=error, next=named + 120 if named else now + TRY_EVERY)


TRIAL_SECONDS = 120  # a trial that has not failed again by then works


ADVICE = {"rate_limit": ("a usage limit", "wait for the reset, or raise the limit"),
          "authentication_failed": ("an expired or invalid login", "run `claude` and /login"),
          "oauth_org_not_allowed": ("a login the organisation refuses", "run `claude` and /login with an allowed account"),
          "cloud_credential_error": ("cloud credentials that do not load", "refresh them")}


def recovered(root: Path, pause: dict, listing: list[dict]) -> bool:
    """A session works again: the trial has lasted without failing, or one that died is busy well after its failure. While
    a trial is under way only its lasting counts."""
    import fleet_delivery

    trial = pause.get("trial")
    if trial and time.time() - trial["at"] < TRIAL_SECONDS:
        return False
    if trial and all(died < trial["at"] for died in pause["died"].values()):
        wrote = fleet_delivery.quiet_at(root, trial["name"], listing)[1]
        if wrote is not None and wrote >= trial["at"]:
            return True
    for name, died in pause["died"].items():
        row, wrote = fleet_delivery.quiet_at(root, name, listing)
        if row and row.get("status") == "busy" and wrote is not None and wrote > died + TRIAL_SECONDS:
            return True
    return False


def try_one(root: Path, name: str) -> str | None:
    """Resume one session to see whether the account works. None when it was not touched; else what came of it."""
    import fleet_delivery
    import fleet_sessions
    import fleet_single
    import fleet_state
    import fleet_wakes

    def may_stop() -> bool:
        return (fleet_sessions.session_state(root, name) == "idle"
                and fleet_delivery.left_alone(root, name, fleet_sessions.session_row(root, name)) is not None)

    if fleet_state.is_cleaned(root, name):
        return None
    with fleet_wakes.lock(root, name) as mine:
        state = fleet_sessions.session_state(root, name) if mine else None
        if state not in ("idle", "stopped") or (state == "idle" and not may_stop()):
            return None
        command = fleet_sessions.wake_command(root, name, "Fleet: the account failed earlier. Continue where you were.")
        if not command:
            return None
        if state == "idle":
            if not may_stop():  # read again: a turn may have begun while the command was built
                return None
            ready = fleet_sessions.stop_and_wait(root, name)
        else:
            ready = fleet_sessions.confirm_gone(root, name) and not fleet_single.live_rows(fleet_sessions.listed_sessions(), root, name)
        if not ready and state == "stopped":
            return None  # nothing was touched: the next one may be tried
        result = fleet_sessions.resume_with(command) if ready else "not-stopped"
        fleet_delivery.log(root, name, "trial", result, "the account failed earlier")
        return result


def account_tick(root: Path, listing: list[dict]) -> None:
    """While the account fails: tell the owner once, try one session when due, and lift the pause when one works."""
    import fleet_core
    import fleet_single
    import fleet_wakes

    pause = paused(root)
    if not pause or not listing:
        return
    now = time.time()
    if recovered(root, pause, listing):
        with pause_edit(root) as state:
            if state.get("died") != pause["died"]:
                return  # one failed while this was looked at
            state.update(died={}, recovered=now, trial=None)
        for name in pause["died"]:
            fleet_wakes.forget(root, name)  # its wakes never reached a turn: they are owed again
        return
    gated = fleet_wakes.gated(root, "wake")
    if not pause.get("told"):
        what, do = ADVICE.get(pause["error"], ("a problem with the account", "check the account"))
        then = ("the wake gate is not auto, so restart one yourself: fleet.py wake <name> --force-restart --run" if gated
                else "one session tries again by itself, and the fleet goes on when it works")
        since = dt.datetime.fromtimestamp(pause["since"]).strftime("%H:%M")
        fleet_single.log_for_owner(root, f"The fleet is paused since {since}: {what} ({pause['error']}). Nothing is woken. "
                                         f"You can {do}; {then}.")
        with pause_edit(root) as state:
            state["told"] = True
    trial = pause.get("trial")
    if now < pause["next"] or (trial and now - trial["at"] < TRIAL_SECONDS) or gated:
        return
    # an agent before the orchestrator: the owner types there
    tries = pause.get("tries", {})  # when each was last tried: the longest ago goes first
    names = sorted({*pause["died"], *fleet_core.active(root)},
                   key=lambda n: (tries.get(n, 0), n == "orchestrator", n not in pause["died"], n))
    tried = None
    for name in (n for n in names if n not in fleet_core.parked(root)):
        if result := try_one(root, name):
            tried, tries = {"name": name, "at": now} if result == "sent" else None, {**tries, name: now}
            break
    with pause_edit(root) as state:
        state.update(trial=tried, tries=tries)
        if all(died < now for died in state.get("died", {}).values()):  # a death since then named its own time
            state["next"] = now + TRY_EVERY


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
