#!/usr/bin/env python3
"""Answers what the plugin only believes about Claude Code. The owner runs it once, from their own terminal.

CLI: live_probe.py [--run] [--only <part>] [--folder <trusted folder>]. Without --run it says what it would do and
starts nothing. When the first session fails, the run ends there with exit code 1. Python 3.9+."""
from __future__ import annotations

import argparse
import dataclasses
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import live_probe_allow
import live_probe_background
import live_probe_events
import live_probe_session
import record
from live_probe_run import (
    MODEL,
    SESSION_USD,
    TOTAL_SECONDS,
    TOTAL_USD,
    Answer,
    Ledger,
    LimitReached,
    SessionFailed,
    Verdict,
    unstoppable,
)

INSIDE = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "SDLC_FLEET_ROOT", "SDLC_AGENT_NAME", "SDLC_AGENT_WORKSPACE", "SDLC_EPIC")
PREFIX = "sdlc-live-probe-"
NOT_STARTED = Verdict(Answer.UNCLEAR, "not started, the first session already failed")


@dataclass(frozen=True)
class Part:
    name: str
    question: str
    estimate: float
    run: Callable[[Ledger, Path], Verdict]


PARTS = (
    Part("review", "what does a plugin agent's SubagentStop hook get, and where is its report?", 0.08, live_probe_events.review),
    Part("allow", "does a plugin hook's allow outrank the auto mode classifier?", 0.08, live_probe_allow.part),
    Part("failure", "what becomes of a call when its hook crashes or is too slow?", 0.10, live_probe_events.failure),
    Part("monitor", "which tool and field does a hook see for a Monitor command?", 0.04, live_probe_events.monitor),
    Part("connectors", "does --strict-mcp-config take away your account connectors?", 0.10, live_probe_session.connectors),
    Part("background", "what does a --bg session keep, what does a prompt become? (needs --folder; bounded by time only, cost not measured)",
         0.00, live_probe_background.not_possible),
    Part("sandbox", "what works in a linked worktree with the sandbox on?", 0.15, live_probe_session.sandbox),
    Part("compact", "is what a PreCompact hook prints used in the summary?", 0.08, live_probe_events.compact),
)


@dataclass(frozen=True)
class Result:
    name: str
    verdict: Verdict
    usd: float


def shown(path: Path) -> str:
    """A path as the screen gets it: without the home folder, which names the user."""
    home = str(Path.home())
    return "~" + str(path)[len(home):] if f"{path}{os.sep}".startswith(home + os.sep) else str(path)


def plan(parts: tuple, place: Path) -> str:
    limits = (f"Limits: at most {TOTAL_USD:g} USD and {TOTAL_SECONDS // 60} minutes; it stops itself at either. Model {MODEL}, "
              f"at most {SESSION_USD:.2f} USD a session, none of your own settings or plugins.")
    where = (f"Everything happens in one new folder, {shown(place)}/{PREFIX}<random>, with local repositories. "
             "It is removed at the end.")
    body = [f"  {part.name:<11} about {part.estimate:.2f} USD  {part.question}" for part in parts]
    return "\n".join([limits, where, "", *body, "", "Nothing was started. Pass --run to start, --only <part> for one part."])


def attempt(part: Part, ledger: Ledger, folder: Path) -> Verdict:
    """One part's verdict. Whatever goes wrong in it is that part's answer, never the end of the run."""
    try:
        folder.mkdir()
        return part.run(ledger, folder)
    except (LimitReached, SessionFailed) as problem:
        return Verdict(Answer.UNCLEAR, str(problem))
    except Exception as problem:  # noqa: BLE001 - its message may hold a path or a model's words, so only its kind is kept
        return Verdict(Answer.UNCLEAR, f"the probe itself failed ({type(problem).__name__})")


def results(parts: tuple, root: Path) -> tuple:
    """(every part's result, whether the first session failed). After that, or a Ctrl-C, no further part starts, and each
    one left says so."""
    ledger, done, left = Ledger(deadline=time.monotonic() + TOTAL_SECONDS), [], list(parts)
    try:
        while left:
            before = ledger.spent
            done.append(Result(left[0].name, attempt(left[0], ledger, root / left[0].name), ledger.spent - before))
            left.pop(0)
            if ledger.broken:
                done += [Result(part.name, NOT_STARTED, 0.0) for part in left]
                break
    except KeyboardInterrupt:
        stopped = Verdict(Answer.UNCLEAR, "the run was interrupted")
        unreported = ledger.spent - sum(result.usd for result in done)
        done += [Result(part.name, stopped, unreported if part is left[0] else 0.0) for part in left]
    return done, ledger.broken


def version() -> str:
    try:
        said = subprocess.run(["claude", "--version"], capture_output=True, text=True, timeout=30, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    found = re.match(r"\d+\.\d+\.\d+", said)
    return found.group(0) if found else "unknown"


def table(done: list) -> str:
    lines = ["| part | answer | what was seen | USD |", "|---|---|---|---|"]
    lines += [f"| {r.name} | {r.verdict.answer.value} | {r.verdict.sentence} | {r.usd:.2f} |" for r in done]
    total = f"Total cost: {sum(r.usd for r in done):.2f} USD (a session that reports none counts as {SESSION_USD:.2f})."
    return "\n".join([*lines, "", total])


def write(text: str) -> Path:
    folder = record.data_dir() / "live-probe"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / time.strftime("%Y-%m-%d-%H%M%S.md")
    path.write_text(text)
    return path


def removed(root: Path) -> None:
    """Exactly the folder this run made, never anything found by a pattern."""
    with unstoppable():
        shutil.rmtree(root, ignore_errors=True)
    if root.exists():
        print(f"Could not remove {shown(root)}: remove it yourself.")


def interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


def run(parts: tuple, place: Path) -> int:
    for name in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(name, interrupt)
    root = Path(tempfile.mkdtemp(prefix=PREFIX, dir=place))
    try:
        (done, broken), claude = results(parts, root), version()
    finally:
        removed(root)
    text = f"# Live probe\n\nClaude Code {claude}, model {MODEL}, {time.strftime('%Y-%m-%d')}.\n\n{table(done)}\n"
    print(text)
    print(shown(write(text)))
    return 1 if broken else 0


def arguments() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="live_probe.py", description=__doc__.splitlines()[0])
    parser.add_argument("--run", action="store_true", help="start the sessions; without it nothing is started")
    parser.add_argument("--only", choices=[part.name for part in PARTS], help="one part")
    parser.add_argument("--folder", type=Path, help="with --only background: a folder Claude Code already trusts, to work in")
    return parser


def chosen(asked: argparse.Namespace) -> tuple:
    """The parts to run. Only a named trusted folder makes the background part start sessions."""
    parts = tuple(part for part in PARTS if asked.only in (None, part.name))
    if asked.folder is None:
        return parts
    return tuple(dataclasses.replace(part, run=live_probe_background.part, estimate=0.40) for part in parts)


def inside_a_repository(folder: Path) -> bool:
    asked = ["git", "-C", str(folder), "rev-parse", "--git-dir"]
    return subprocess.run(asked, capture_output=True, check=False).returncode == 0


def main(argv: list) -> int:
    parser = arguments()
    asked = parser.parse_args(argv)
    if asked.folder is not None and (asked.only != "background" or not asked.folder.is_dir()):
        parser.error("--folder is a folder that exists, and goes with --only background")
    if asked.folder is not None and inside_a_repository(asked.folder):
        parser.error("--folder must be outside every git repository: the probe never works inside one of yours")
    place = asked.folder.resolve() if asked.folder is not None else Path.home()
    if not asked.run:
        print(plan(chosen(asked), place))
        return 0
    if any(os.environ.get(name) for name in INSIDE):
        print("live_probe: run this from your own terminal, not from inside a Claude session or a fleet.", file=sys.stderr)
        return 2
    return run(chosen(asked), place)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
