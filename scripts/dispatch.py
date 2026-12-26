#!/usr/bin/env python3
"""One process per hook event: `dispatch.py <Event>` reads the event once and runs that event's checks in-process, in the order
hooks.json used to start them as separate Python processes. Output is merged, the exit code is the worst one, and a PreToolUse
crash blocks. Python 3.9+."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import time
from typing import Callable

RANK = {"deny": 3, "ask": 2, "allow": 1}


def tick() -> int:
    import state
    return state.main(["state.py", "tick"])


def phase() -> int:
    import state
    return state.phase_hook()


def record() -> int:
    import record as rec
    return rec.hook()


def nudge() -> int:
    import bus
    return bus.nudge()


def deliver() -> int:
    if not os.environ.get("SDLC_FLEET_ROOT"):
        return 0
    import bus
    return bus.deliver()


def run(module: str) -> Callable[[], int]:
    def call() -> int:
        return __import__(module).main()
    return call


BASH_PRE = (("guard", run("guard")), ("isolate", run("isolate")))
CHECKS = {
    "UserPromptSubmit": {"*": (("tick", tick), ("record", record), ("nudge", nudge))},
    "PreToolUse": {"Bash": BASH_PRE, **{tool: (("isolate", run("isolate")),) for tool in ("Write", "Edit", "MultiEdit", "NotebookEdit", "SendMessage")}},
    "PostToolUse": {
        **{tool: (("scan", run("scan")), ("notify", run("notify"))) for tool in ("Edit", "Write", "MultiEdit")},
        "Bash": (("prlink", run("prlink")), ("deliver", deliver), ("record", record)),
        "Skill": (("record", record), ("phase", phase)),
    },
}


def checks_for(event_name: str, tool: str) -> tuple:
    table = CHECKS.get(event_name, {})
    return table.get("*") or table.get(tool, ())


def run_one(name: str, check: Callable[[], int], raw: str) -> tuple[int, str, str]:
    """The check's exit code and what it printed; a crash is code 1 with its message (the caller decides if that blocks)."""
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        sys.stdin = io.StringIO(raw)
        try:
            result = check()
            code = result if isinstance(result, int) else 0
        except SystemExit as stop:
            code = stop.code if isinstance(stop.code, int) else (0 if stop.code is None else 1)
            if isinstance(stop.code, str):
                print(stop.code, file=sys.stderr)
        except Exception as exc:
            print(f"sdlc: {name} could not run ({exc})", file=sys.stderr)
            code = 1
    return code, out.getvalue(), err.getvalue()


def merge(event_name: str, outputs: list) -> str:
    """Hook JSON merges (strictest decision wins, reasons and context joined); plain text is concatenated."""
    texts, decisions, contexts = [], [], []
    for text in outputs:
        try:
            body = json.loads(text)["hookSpecificOutput"]
        except (ValueError, KeyError, TypeError):
            texts.append(text)
            continue
        if "permissionDecision" in body:
            decisions.append(body)
        if "additionalContext" in body:
            contexts.append(body["additionalContext"])
    body = {}
    if decisions:
        best = max(decisions, key=lambda d: RANK.get(d["permissionDecision"], 0))
        reasons = [d.get("permissionDecisionReason", "") for d in decisions if d["permissionDecision"] == best["permissionDecision"]]
        body = {**best, "permissionDecisionReason": "; ".join(r for r in reasons if r)}
    if contexts:
        body = {"hookEventName": event_name, **body, "additionalContext": "\n".join(contexts)}
    return "".join(t if t.endswith("\n") else t + "\n" for t in texts if t) + (json.dumps({"hookSpecificOutput": body}) + "\n" if body else "")


def clock() -> tuple[float, float]:
    """(wall ms, CPU ms of this process and the programs it waited for)."""
    try:
        import hooktime
        return time.perf_counter() * 1000, hooktime.cpu_ms()
    except Exception:  # telemetry must never turn a gate's answer into a crash
        return 0.0, 0.0


def spent(began: tuple[float, float]) -> list:
    return [round(now - then, 1) for now, then in zip(clock(), began)]


def log(event_name: str, seen: dict, began: float) -> None:
    try:
        import hooktime
        hooktime.write_row(event_name, seen.get("tool", ""), seen.get("sid"), (time.perf_counter() - began) * 1000, seen.get("checks", {}))
    except Exception:  # telemetry must never turn a gate's answer into a crash
        pass


def decided(code: int, out: str, err: str) -> tuple[str, str] | None:
    """What a PreToolUse check said: its JSON decision, else a block by exit code; a silent pass is no decision."""
    for line in out.splitlines():
        try:
            body = json.loads(line)["hookSpecificOutput"]
            return body["permissionDecision"], str(body.get("permissionDecisionReason", ""))
        except (ValueError, KeyError, TypeError):
            continue
    return ("block", err) if code == 2 else None


def log_decision(name: str, answer: tuple[int, str, str], event: dict) -> None:
    try:
        import events
        if outcome := decided(*answer):
            events.decision(name, outcome, event.get("cwd"))
    except Exception:  # telemetry must never turn a gate's answer into a crash
        pass


def dispatch(event_name: str, raw: str, seen: dict | None = None) -> tuple[int, str, str]:
    """seen: filled with what the timing row says about this process."""
    try:
        event = json.loads(raw) if raw.strip() else {}  # an empty PreToolUse event has no tool and is refused below
        if not isinstance(event, dict):
            raise ValueError("event is not an object")
    except ValueError as exc:
        return (2, "", f"sdlc: {event_name} hook could not read its event ({exc})\n") if event_name == "PreToolUse" else (0, "", "")
    if event_name == "PreToolUse" and not event.get("tool_name"):
        return 2, "", "sdlc: PreToolUse event names no tool; blocked\n"
    codes, outs, errs = [], [], []
    seen = {} if seen is None else seen
    seen.update(tool=str(event.get("tool_name", "")), sid=event.get("session_id"), checks={})
    for name, check in checks_for(event_name, seen["tool"]):
        began = clock()
        code, out, err = run_one(name, check, raw)
        if code and event_name == "PreToolUse" and code != 2:
            code, err = 2, err or f"sdlc: {name} hook failed\n"
        codes.append(code)
        outs.append(out)
        errs.append(err)
        seen["checks"][name] = spent(began)
        if event_name == "PreToolUse":  # after the timing, so writing the row is not billed to the gate
            log_decision(name, (code, out, err), event)
    worst = 2 if 2 in codes else next((c for c in codes if c), 0)
    return worst, merge(event_name, outs), "".join(errs)


def main(argv: list) -> int:
    began = time.perf_counter()
    event_name, seen = argv[1] if len(argv) > 1 else "", {}
    code, out, err = dispatch(event_name, sys.stdin.read() if not sys.stdin.isatty() else "", seen)
    sys.stdout.write(out)
    sys.stderr.write(err)
    log(event_name, seen, began)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
