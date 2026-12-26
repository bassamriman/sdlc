"""What every part of the live probe shares: the limits, one bounded claude session, the verdict. Python 3.9+.

A session is started only while the sum of what was reported plus one session's cap stays under the total, and only
before the deadline. One that reports no cost counts as its cap. It runs in its own process group, so that a session
past its time, or an interrupted run, is ended with everything it started. Why a session failed goes to the screen
only; a first session that fails marks the ledger, so that the run ends there."""
from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Generator
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

MODEL = "claude-haiku-5-5"
SESSION_USD = 0.20
TOTAL_USD = 2.00
TOTAL_SECONDS = 15 * 60
SESSION_SECONDS = 240
ENDING_SECONDS = 5
SHOWN_CHARACTERS = 200
BOUNDS = ("error_max_turns", "error_max_budget_usd")


class Answer(Enum):
    YES = "yes"
    NO = "no"
    UNCLEAR = "unclear"


@dataclass(frozen=True)
class Verdict:
    """One part's answer. The sentence is built from the probe's own words only, so that it may be published."""
    answer: Answer
    sentence: str


class LimitReached(Exception):
    pass


class SessionFailed(Exception):
    pass


@dataclass
class Ledger:
    deadline: float
    spent: float = 0.0
    sessions: int = 0
    broken: bool = False

    def seconds_for_next(self) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise LimitReached("the time limit was reached")
        if self.spent + SESSION_USD > TOTAL_USD:
            raise LimitReached("the spending limit was reached")
        return min(left, SESSION_SECONDS)


@dataclass(frozen=True)
class Connectors:
    """What a session gets of the owner's connectors and MCP servers."""
    flags: tuple
    env: tuple


SHUT_OUT = Connectors(("--strict-mcp-config",), (("ENABLE_CLAUDEAI_MCP_SERVERS", "false"),))
LEFT_IN = Connectors((), ())


@dataclass(frozen=True)
class Session:
    cwd: Path
    flags: tuple
    prompt: str
    turns: int = 6
    connectors: Connectors = SHUT_OUT


def arguments(session: Session) -> list:
    bounded = ["--model", MODEL, "--max-turns", str(session.turns), "--max-budget-usd", f"{SESSION_USD:.2f}"]
    apart = ["--setting-sources", "project", "--no-session-persistence", "--output-format", "stream-json", "--verbose"]
    return ["claude", "-p", *bounded, *apart, *session.connectors.flags, *session.flags]


def parsed(output: str) -> tuple:
    events = []
    for line in output.splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    return tuple(event for event in events if isinstance(event, dict))


def descendants(pid: int) -> list:
    """Every process started below `pid`: a shell command of a session runs in a process group of its own."""
    listed = subprocess.run(["ps", "-Ao", "pid=,ppid="], capture_output=True, text=True, check=False).stdout
    pairs = [line.split() for line in listed.splitlines() if len(line.split()) == 2]
    found = [pid]
    for parent in found:
        found += [int(child) for child, above in pairs if int(above) == parent]
    return found[1:]


def signalled(send, target: int, number: int) -> None:
    try:
        send(target, number)
    except (ProcessLookupError, PermissionError):
        pass


def gathered(process: subprocess.Popen) -> None:
    try:
        process.communicate(timeout=ENDING_SECONDS)
    except (subprocess.TimeoutExpired, ValueError):
        pass


@contextlib.contextmanager
def unstoppable() -> Generator[None, None, None]:
    """A clean-up that a second Ctrl-C or a closing terminal does not cut short."""
    names = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    before = [signal.signal(name, signal.SIG_IGN) for name in names]
    try:
        yield
    finally:
        for name, handler in zip(names, before):
            signal.signal(name, handler)


def end(process: subprocess.Popen) -> None:
    """Ask the session to stop, then kill it and everything it started."""
    with unstoppable():
        family = descendants(process.pid)
        signalled(os.killpg, process.pid, signal.SIGTERM)
        gathered(process)
        for pid in family:
            signalled(os.kill, pid, signal.SIGKILL)
        signalled(os.killpg, process.pid, signal.SIGKILL)
        gathered(process)


def output_of(session: Session, seconds: float) -> tuple:
    """(stdout, its exit code, stderr). A session past its time, or one a Ctrl-C interrupts, is ended first."""
    with tempfile.TemporaryFile("w+", errors="replace") as errors:
        printed, code = communicated(session, seconds, errors)
        errors.seek(0)
        return printed, code, errors.read()


def communicated(session: Session, seconds: float, errors) -> tuple:
    process = subprocess.Popen(arguments(session), cwd=session.cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=errors, text=True, start_new_session=True,
                               env={**os.environ, **dict(session.connectors.env)})
    try:
        printed, _ = process.communicate(session.prompt, timeout=seconds)
    except subprocess.TimeoutExpired:
        end(process)
        return "", None
    except BaseException:
        end(process)
        raise
    signalled(os.killpg, process.pid, signal.SIGKILL)
    return printed, process.returncode


def cost_of(events: tuple) -> float:
    costs = [e.get("total_cost_usd") for e in events if e.get("type") == "result"]
    return float(costs[-1]) if costs and isinstance(costs[-1], (int, float)) else SESSION_USD


def complain(said: str) -> None:
    """The last line of what went wrong, for the owner's screen. It is never part of a verdict or the result file."""
    lines = ("".join(filter(str.isprintable, line)).strip() for line in said.splitlines())
    last = next((line for line in reversed(tuple(lines)) if line), "")
    if last:
        print(f"live_probe: claude said: {last[:SHOWN_CHARACTERS]}", file=sys.stderr)


NOT_ON_PATH = "claude could not be started: is it a program on your PATH, not only a shell alias?"


def run_claude(ledger: Ledger, session: Session) -> tuple:
    """The session's events. Raises LimitReached before starting one, SessionFailed when one gives no result or the
    first one ends in an error that is not one of its own bounds."""
    seconds, events, code = ledger.seconds_for_next(), (), None
    first = ledger.sessions == 0
    ledger.sessions += 1
    try:
        printed, code, errors = output_of(session, seconds)
        events = parsed(printed)
    except OSError as problem:
        ledger.broken = ledger.broken or first
        complain(NOT_ON_PATH)
        raise SessionFailed("claude could not be started") from problem
    except BaseException:
        ledger.spent += SESSION_USD
        raise
    ledger.spent += cost_of(events)
    result = next((e for e in reversed(events) if e.get("type") == "result"), None)
    failed = result is None or (bool(result.get("is_error")) and result.get("subtype") not in BOUNDS)
    if failed:
        complain(str((result or {}).get("result") or "") or errors)
        ledger.broken = ledger.broken or first
    if result is None:
        ended = "was stopped at its time limit" if code is None else f"ended with code {code}"
        raise SessionFailed(f"a session gave no result: it {ended}")
    if failed and first:
        raise SessionFailed("a session ended in an error")
    return events


def init_of(events: tuple) -> dict:
    return next((e for e in events if e.get("type") == "system" and e.get("subtype") == "init"), {})
