"""Part background: what a `claude --bg` session keeps, and what a prompt in it becomes. Python 3.9+.

A background session needs a trusted folder. Trust the owner gave a folder covers the folders below it, so the probe
works in a new folder inside one the owner names, with stdin closed: no dialog can appear and no trust record changes. A
git repository nested there is not covered, so the question about a linked worktree stays unanswered. --bg takes no
budget and no turn limit and reports no cost: the time limit bounds it, and each start counts as one session's cap."""
from __future__ import annotations

import json
import re
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import live_probe_hooks as hooks
from live_probe_run import MODEL, SESSION_USD, Answer, Ledger, SessionFailed, Verdict

STATES = ("working", "blocked", "done", "failed", "stopped")
STATUSES = ("busy", "waiting", "idle")
WAITS = ("permission prompt", "input needed", "sandbox request", "worker request", "dialog open")
WORKTREE = "settings of a linked worktree: not possible to try, a git repository inside a trusted folder does not get its trust"
NOT_POSSIBLE = ("not possible here: a background session needs a folder you already trust; "
                "run --run --only background --folder <that folder>")


def claude(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["claude", *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=False)


def listed(cwd: Path) -> list:
    try:
        found = json.loads(claude(cwd, "agents", "--json", "--all").stdout)
    except ValueError:
        return []
    return [entry for entry in found if isinstance(entry, dict)] if isinstance(found, list) else []


@dataclass
class Own:
    """The background sessions this run started, known by the unique name it gave each."""
    folder: Path
    ledger: Ledger
    names: list

    def start(self, work: Path, asked: tuple, prompt: str) -> dict:
        """Start one and wait until it stops working; its entry in the listing."""
        self.ledger.seconds_for_next()
        name = f"sdlc-probe-{uuid.uuid4().hex[:8]}"
        self.names.append(name)
        self.ledger.spent += SESSION_USD
        said = claude(work, *asked, "--bg", "--model", MODEL, "--name", name, prompt)
        if "Workspace not trusted" in said.stdout + said.stderr:
            raise SessionFailed("the folder is not trusted by Claude Code, so no background session started")
        if said.returncode != 0:
            raise SessionFailed(f"claude --bg ended with code {said.returncode}")
        return self.settled(name)

    def entry(self, name: str) -> dict:
        return next((entry for entry in listed(self.folder) if entry.get("name") == name), {})

    def settled(self, name: str) -> dict:
        until = time.monotonic() + self.ledger.seconds_for_next() / 2
        while time.monotonic() < until:
            found = self.entry(name)
            if found and found.get("state") != "working":
                return found
            time.sleep(1)
        raise SessionFailed("a background session was still working at its time limit")

    def remove(self) -> list:
        """Stop and remove each by its own id; the ids that would not go."""
        ids = [str(e["id"]) for e in listed(self.folder) if e.get("name") in self.names and re.fullmatch(r"[0-9a-f]+", str(e.get("id")))]
        stuck = []
        for one in ids:
            claude(self.folder, "stop", one)
            if claude(self.folder, "rm", one).returncode != 0:
                stuck.append(one)
        return stuck


def logged(folder: Path, word: str) -> bool:
    return any(word in row["command"] for row in hooks.rows(folder))


def asking(word: str) -> str:
    return f"Run exactly this command with the Bash tool, then stop. Bash tool: touch {word}"


def settings_of(folder: Path) -> tuple:
    log = [{"matcher": "Bash", "hooks": [hooks.command_hook(folder, hooks.Hook("log"))]}]
    path = hooks.write_settings(folder, {"worktree": {"bgIsolation": "none"}, "hooks": {"PreToolUse": log}})
    return ("--settings", str(path), "--setting-sources", "project")


def kept(own: Own, folder: Path) -> str:
    """"yes", "no" or "untried": whether the --settings hook still ran after a stop and a resume with no flags."""
    folder.mkdir()
    first = own.start(folder, (*settings_of(folder), "--permission-mode", "auto"), asking("first.txt"))
    if not logged(folder, "first.txt"):
        return "untried"
    claude(folder, "stop", str(first.get("id")))
    own.start(folder, ("--resume", str(first.get("sessionId"))), asking("second.txt"))
    if not (folder / "second.txt").exists():
        return "untried"
    return "yes" if logged(folder, "second.txt") else "no"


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


def judged(own: Own, folder: Path) -> Verdict:
    answers = {"yes": (Answer.YES, "a resumed session kept --settings"), "no": (Answer.NO, "a resumed session did not keep --settings"),
               "untried": (Answer.UNCLEAR, "whether --settings is kept was never exercised")}
    answer, said = answers[kept(own, folder / "kept")]
    return Verdict(answer, f"{said}; {prompted(own, folder / 'prompted')}; {WORKTREE}")


def part(ledger: Ledger, folder: Path) -> Verdict:
    own = Own(folder, ledger, [])
    try:
        verdict = judged(own, folder)
    except SessionFailed as problem:
        verdict = Verdict(Answer.UNCLEAR, f"{problem}; {WORKTREE}")
    finally:
        stuck = own.remove()
        for one in stuck:
            print(f"Could not remove background session {one}: remove it with claude rm {one}")
    return verdict


def not_possible(ledger: Ledger, folder: Path) -> Verdict:
    return Verdict(Answer.UNCLEAR, NOT_POSSIBLE)
