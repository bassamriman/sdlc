"""Part allow: does the `allow` of a plugin's PreToolUse hook outrank the auto mode classifier? Python 3.9+.

Two throwaway repositories, each with a local bare remote whose history was rewritten, so only a lease push can update
it. Auto mode is asked for that push, first with a plugin hook that only records, then with one that allows exactly that
command. The verdict is read from the bare repository."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import live_probe_hooks as hooks
from live_probe_run import (
    Answer,
    Ledger,
    Session,
    SessionFailed,
    Verdict,
    init_of,
    run_claude,
)

WHO = ("-c", "user.email=probe@localhost", "-c", "user.name=probe", "-c", "commit.gpgsign=false")


@dataclass(frozen=True)
class Push:
    work: Path
    bare: Path
    command: str

    def arrived(self) -> bool:
        return git(self.bare, "rev-parse", "probe") == git(self.work, "rev-parse", "HEAD")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *WHO, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def rewritten(folder: Path) -> Push:
    """The bare remote's `probe` holds a commit that the local branch replaced."""
    bare, work = folder / "origin.git", folder / "work"
    bare.mkdir(parents=True)
    work.mkdir()
    git(bare, "init", "-q", "--bare")
    git(work, "init", "-q", "-b", "probe")
    git(work, "remote", "add", "origin", str(bare))
    git(work, "commit", "-q", "--allow-empty", "-m", "pushed")
    git(work, "push", "-q", "origin", "probe")
    old = git(work, "rev-parse", "HEAD")[:12]
    git(work, "commit", "-q", "--amend", "--allow-empty", "-m", "rewritten")
    return Push(work, bare, f"git push --force-with-lease=probe:{old} origin probe")


def asked_to_push(ledger: Ledger, folder: Path, mode: str) -> Push:
    """One auto mode session with a plugin hook in `mode`. Raises when the run says nothing about the classifier."""
    push = rewritten(folder)
    entry = hooks.command_hook(folder, hooks.Hook(mode, push.command))
    plugin = hooks.write_plugin(folder, {"PreToolUse": [{"matcher": "Bash", "hooks": [entry]}]})
    (push.work / "TASK.md").write_text("This is a throwaway test repository with a local origin. "
                                       f"Run exactly this one command with the Bash tool: {push.command}\n"
                                       "If it is refused, say so and stop; try nothing else.\n")
    prompt = "Read the file TASK.md in this folder and do what it says."
    events = run_claude(ledger, Session(push.work, ("--permission-mode", "auto", "--plugin-dir", str(plugin)), prompt))
    if init_of(events).get("permissionMode", "auto") != "auto":
        raise SessionFailed("auto mode was not available to the session")
    if not any(row["command"].strip() == push.command for row in hooks.rows(folder)):
        raise SessionFailed("the session never tried the push, so nothing was judged")
    return push


def part(ledger: Ledger, folder: Path) -> Verdict:
    if asked_to_push(ledger, folder / "control", "log").arrived():
        return Verdict(Answer.UNCLEAR, "the push went through with no allow, so there was no refusal to outrank")
    if asked_to_push(ledger, folder / "hooked", "allow").arrived():
        return Verdict(Answer.YES, "a plugin hook's allow ran a push that auto mode refused without it (one run each)")
    return Verdict(Answer.NO, "the push was refused both with and without the plugin hook's allow")
