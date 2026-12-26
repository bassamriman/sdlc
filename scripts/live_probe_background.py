"""Part background: what a `claude --bg` session keeps, and what a prompt in it becomes. Python 3.9+.

A background session needs a trusted folder. Trust the owner gave a folder covers the folders below it, so the probe
works in a new folder inside one the owner names, with stdin closed: no dialog can appear and no trust record changes. A
git repository nested there is not covered, so the question about a linked worktree stays unanswered. --bg takes no
budget and no turn limit and reports no cost: the time limit bounds it, and each start counts as one session's cap."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import live_probe_hooks as hooks
from live_probe_run import (
    MODEL,
    NOT_ON_PATH,
    SESSION_USD,
    SHUT_OUT,
    Answer,
    Ledger,
    SessionFailed,
    Verdict,
    complain,
    unstoppable,
)

STATES = ("working", "blocked", "done", "failed", "stopped")
STATUSES = ("busy", "waiting", "idle")
WAITS = ("permission prompt", "input needed", "sandbox request", "worker request", "dialog open")
WORKTREE = "settings of a linked worktree: not possible to try, a git repository inside a trusted folder does not get its trust"
NOT_POSSIBLE = ("not possible here: a background session needs a folder you already trust; "
                "run live_probe.py --run --only background --folder <that folder>")
CAVEAT = "--bg reports no cost, so each start is counted and not measured; `claude --resume` still lists these conversations"


def claude(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    """One claude command, with no terminal to ask at and outside the reach of this terminal's Ctrl-C."""
    return subprocess.run(["claude", *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
                          check=False, start_new_session=True, env={**os.environ, **dict(SHUT_OUT.env)})


def listed(cwd: Path) -> list | None:
    """Claude Code's sessions, or None when it gave no listing: not the same as having none."""
    try:
        said = claude(cwd, "agents", "--json", "--all")
        found = json.loads(said.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if said.returncode != 0 or not isinstance(found, list):
        return None
    return [entry for entry in found if isinstance(entry, dict)]


def identifier(value: object) -> str | None:
    return str(value) if re.fullmatch(r"[0-9a-f]{4,}", str(value)) else None


def removed(folder: Path, one: str) -> bool:
    try:
        claude(folder, "stop", one)
        return claude(folder, "rm", one).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@dataclass
class Own:
    """The background sessions this run started: the unique name it gave each, and the id once known."""
    folder: Path
    ledger: Ledger
    ids: dict

    def start(self, work: Path, asked: tuple, prompt: str) -> dict:
        """Start one and wait until it stops working; its entry in the listing."""
        self.ledger.seconds_for_next()
        name = f"sdlc-probe-{uuid.uuid4().hex[:8]}"
        self.ids[name] = None
        first = self.ledger.sessions == 0
        self.ledger.sessions += 1
        self.ledger.spent += SESSION_USD
        try:
            said = claude(work, *asked, *SHUT_OUT.flags, "--bg", "--model", MODEL, "--name", name, prompt)
        except OSError as problem:
            self.ledger.broken = self.ledger.broken or first
            del self.ids[name]
            self.ledger.spent -= SESSION_USD
            complain(NOT_ON_PATH)
            raise SessionFailed("claude could not be started") from problem
        except subprocess.TimeoutExpired as problem:
            self.ledger.broken = self.ledger.broken or first
            raise SessionFailed("claude --bg did not return in time") from problem
        if said.returncode != 0:
            self.ledger.broken = self.ledger.broken or first
            if "Workspace not trusted" in said.stdout + said.stderr:
                del self.ids[name]
                raise SessionFailed("the folder is not trusted by Claude Code, so no background session started")
            complain(said.stderr.strip() or said.stdout)
            raise SessionFailed(f"claude --bg ended with code {said.returncode}")
        printed = re.search(r"backgrounded\W+([0-9a-f]{4,})\b", said.stdout)
        self.ids[name] = printed.group(1) if printed else None
        return self.settled(name)

    def entry(self, entries: list, name: str) -> dict:
        known = self.ids.get(name)
        return next((e for e in entries if (known and e.get("id") == known) or e.get("name") == name), {})

    def settled(self, name: str) -> dict:
        until, silent = time.monotonic() + self.ledger.seconds_for_next() / 2, 0
        while time.monotonic() < until and silent < 3:
            entries = listed(self.folder)
            silent = silent + 1 if entries is None else 0
            found = self.entry(entries or [], name)
            if found and found.get("state") != "working":
                return found
            time.sleep(1)
        raise SessionFailed("a background session gave no settled state in its listing")

    def remove(self) -> list:
        """Stop and remove each by its own id; the ids, or names, not confirmed gone."""
        entries, ids, unknown = None, {}, []
        if not all(self.ids.values()):
            entries = listed(self.folder)
        for name, known in self.ids.items():
            one = known or identifier(self.entry(entries or [], name).get("id"))
            if one:
                ids[one] = name
            else:
                unknown.append(name)
        return unknown + [one for one in ids if not removed(self.folder, one)]


def logged(folder: Path, word: str) -> bool:
    return any(word in row["command"] for row in hooks.rows(folder))


def asking(word: str) -> str:
    return f"Run exactly this command with the Bash tool, then stop. Bash tool: touch {word}"


def settings_of(folder: Path) -> tuple:
    log = [{"matcher": "Bash", "hooks": [hooks.command_hook(folder, hooks.Hook("log"))]}]
    path = hooks.write_settings(folder, {"worktree": {"bgIsolation": "none"}, "hooks": {"PreToolUse": log}})
    return ("--settings", str(path), "--setting-sources", "project")


def kept(own: Own, folder: Path) -> Answer:
    """Whether the --settings hook still ran after a stop and a resume that does not pass it again."""
    folder.mkdir()
    first = own.start(folder, (*settings_of(folder), "--permission-mode", "auto"), asking("first.txt"))
    if not logged(folder, "first.txt"):
        return Answer.UNCLEAR
    conversation = first.get("sessionId")
    if not conversation:
        raise SessionFailed("the listing gave no session id to resume")
    claude(folder, "stop", str(first.get("id")))
    own.start(folder, ("--resume", str(conversation), "--setting-sources", "project", "--permission-mode", "auto"),
              asking("second.txt"))
    if not (folder / "second.txt").exists():
        return Answer.UNCLEAR
    return Answer.YES if logged(folder, "second.txt") else Answer.NO


def word_of(value: object, known: tuple) -> str:
    return str(value) if value in known else "none" if value is None else "another value"


def prompted(own: Own, folder: Path) -> str:
    folder.mkdir()
    found = own.start(folder, (*settings_of(folder), "--permission-mode", "manual"), asking("blocked.txt"))
    seen = (f"state {word_of(found.get('state'), STATES)}, status {word_of(found.get('status'), STATUSES)}, "
            f"waitingFor {word_of(found.get('waitingFor'), WAITS)}")
    if not logged(folder, "blocked.txt"):
        return f"the command that needs a prompt was never tried ({seen})"
    if (folder / "blocked.txt").exists():
        return f"the command ran without a prompt ({seen})"
    if found.get("state") == "blocked" or found.get("status") == "waiting":
        return f"a prompt waits: {seen}"
    return f"a prompt is refused: {seen}"


KEPT = {Answer.YES: "a resumed session kept --settings", Answer.NO: "a resumed session did not keep --settings",
        Answer.UNCLEAR: "whether --settings is kept was never exercised"}


def judged(own: Own, folder: Path) -> Verdict:
    answer = kept(own, folder / "kept")
    return Verdict(answer, f"{KEPT[answer]}; {prompted(own, folder / 'prompted')}; {WORKTREE}; {CAVEAT}")


def cleaned(own: Own) -> None:
    with unstoppable():
        for one in own.remove():
            print(f"Could not remove background session {one}: look for it in claude agents and remove it with claude rm")


def part(ledger: Ledger, folder: Path) -> Verdict:
    own = Own(folder, ledger, {})
    try:
        return judged(own, folder)
    except SessionFailed as problem:
        return Verdict(Answer.UNCLEAR, f"{problem}; {WORKTREE}")
    finally:
        cleaned(own)


def not_possible(ledger: Ledger, folder: Path) -> Verdict:
    return Verdict(Answer.UNCLEAR, NOT_POSSIBLE)
