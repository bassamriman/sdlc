#!/usr/bin/env python3
"""Run the stack's check sequence in order, stop at the first failure, record a green tree."""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import events
import fleet
import perf
import state as st


MISSING_TOOL = re.compile(r"command not found|Failed to spawn|No such file or directory: '[^']+'|not found in PATH|is not recognized", re.I)
OPTIONAL = {"lint", "format", "fmt"}  # a missing linter is an environment gap; tests and types never pass by absence


def run(command: str, cwd) -> tuple[str, str]:
    """pass, fail or missing (the tool itself could not be started), with the output tail."""
    out = subprocess.run(command, shell=True, cwd=cwd, capture_output=True, text=True)
    text = (out.stdout + out.stderr).strip()
    tail = "\n".join(text.splitlines()[-12:])
    if out.returncode == 0:
        return "pass", tail
    return ("missing" if out.returncode == 127 or MISSING_TOOL.search(text[-600:]) else "fail"), tail


def load_stack(root) -> dict | str:
    """The parsed stack, or the line to print when it cannot be used."""
    target = root / ".sdlc" / "stack.json"
    if not target.exists():
        return "no .sdlc/stack.json: run /sdlc:init"
    try:
        return json.loads(target.read_text())
    except ValueError as exc:
        return f"malformed .sdlc/stack.json ({exc}): fix it or delete it and run /sdlc:init"


def definition_hash(stack: dict) -> str:
    """Names what "green" ran: the commands and their order, as loaded."""
    chosen = {name: stack.get("commands", {}).get(name) for name in stack.get("check", [])}
    return hashlib.sha1(json.dumps([stack.get("check", []), chosen], sort_keys=True).encode()).hexdigest()[:12]


def run_step(name: str, command: str, root, verdicts: dict) -> bool:
    verdict, tail = run(command, root)
    verdicts[name] = verdict
    if verdict == "missing" and name in OPTIONAL:
        print(f"MISSING {name}: {command} (tool not installed; not blocking). Fix .sdlc/stack.json, e.g. `uvx ruff check .` or `npx eslint .`")
        return True
    print(f"{verdict.upper()} {name}: {command}")
    if verdict != "pass":
        print(tail)
    return verdict == "pass"


def run_checks(stack: dict, root) -> bool:
    """True only when at least one command ran and every one passed; stops at the first failure."""
    verdicts: dict = {}
    green = run_sequence(stack, root, verdicts)
    events.check(str(root), {"definition": definition_hash(stack), "steps": verdicts, "green": green})
    return green


def run_sequence(stack: dict, root, verdicts: dict) -> bool:
    commands, ran = stack.get("commands", {}), 0
    for name in stack.get("check", []):
        if not commands.get(name):
            print(f"SKIP {name}: no command in stack.json")
            continue
        ran += 1
        if not run_step(name, commands[name], root, verdicts):
            return False
    if stack.get("mode") == "docs-only":
        print("DOCS-ONLY: this repo has no runnable test command (init recorded mode docs-only); only the checks above ran. Add a command to .sdlc/stack.json and drop mode once code lands")
        return True
    if ran == 0:
        print("RED: nothing ran; fill commands in .sdlc/stack.json")
    return ran > 0


HELD = "SDLC_CHECK_SLOT_HELD"  # inherited by the gate's commands, so a check they run does not wait on its parent's slot


def slot_limit(fleet_root: Path) -> int | None:
    """fleet.json "check_slots": a value that is not a positive number tightens to one. Unset: a fleet of more than three agents
    gets cores divided by four (at least one), a smaller fleet is unlimited."""
    spec = fleet._load(fleet_root / ".sdlc" / "fleet.json", {})
    value = spec.get("check_slots")
    if value is None:
        return max(1, (os.cpu_count() or 1) // 4) if len(spec.get("agents", [])) > 3 else None
    return value if type(value) is int and value > 0 else 1


def try_lock(path: Path):
    """The open, exclusively locked file, or None when another check holds it."""
    handle = path.open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except BlockingIOError:
        handle.close()
        return None


def acquire_slot(folder: Path, limit: int):
    """The first free slot's locked file, waiting for one when all are busy."""
    waiting = False
    while not (handle := next(filter(None, (try_lock(folder / f"{i}.lock") for i in range(limit))), None)):
        if not waiting:
            print(f"WAIT: all {limit} check slot(s) of the fleet are busy", flush=True)
            waiting = True
        time.sleep(1)
    return handle


@contextlib.contextmanager
def check_slot():
    """Hold one of the fleet's check slots while the gate runs, so many agents do not run heavy tests at once. The lock
    goes with the process, so a killed check frees its slot."""
    root = os.environ.get("SDLC_FLEET_ROOT")
    limit = slot_limit(Path(root)) if root and not os.environ.get(HELD) else None
    if limit is None:
        yield
        return
    folder = Path(root) / ".sdlc" / "slots"
    folder.mkdir(parents=True, exist_ok=True)
    with acquire_slot(folder, limit):
        os.environ[HELD] = "1"
        yield


RECORD = Path(__file__).resolve().parent.parent / "skills" / "check" / "references" / "record.md"  # the commit gate refuses a message without it


def main() -> int:
    root = st.root()
    stack = load_stack(root)
    if isinstance(stack, str):
        print(stack)
        return 2
    with check_slot():
        green = run_checks(stack, root) and perf.gate(stack, root)
    if not green:
        return 1
    st.mark_checked()
    print("GREEN: tree recorded, commit is unblocked")
    print(f"commit record template: {RECORD}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
