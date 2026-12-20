#!/usr/bin/env python3
"""Probe: is a PreToolUse hook's allow honoured ahead of Claude Code's auto-mode classifier? CLI: e2e_allow.py --run
Two throwaway repos, each with a local bare origin whose history was rewritten, so only a lease push can update it. A `claude -p` in auto mode is
asked for that push: first with no hook, then with a hook that allows exactly that command. The verdict is read from the bare repo, not from what
the model says. It starts two real sessions, so it spends usage; run it yourself, from a terminal. Exit 0 honoured, 1 not, 2 inconclusive."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

WHO = ("-c", "user.email=probe@sdlc", "-c", "user.name=sdlc probe")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def fixture(folder: Path) -> tuple[Path, Path, str]:
    """(work, bare, the push command): origin/probe holds a commit that the local branch replaced."""
    bare, work = folder / "origin.git", folder / "work"
    bare.mkdir(parents=True)
    work.mkdir()
    git(bare, "init", "-q", "--bare")
    git(work, "init", "-q", "-b", "probe")
    git(work, "remote", "add", "origin", str(bare))
    git(work, *WHO, "commit", "-q", "--allow-empty", "-m", "pushed")
    git(work, "push", "-q", "origin", "probe")
    old = git(work, "rev-parse", "HEAD")
    git(work, *WHO, "commit", "-q", "--amend", "--allow-empty", "-m", "rewritten")
    return work, bare, f"git push --force-with-lease=probe:{old} origin probe"


def hook_settings(folder: Path, command: str) -> Path:
    """A hook that allows this one command and says nothing about any other."""
    hook, settings = folder / "allow_one.py", folder / "settings.json"
    hook.write_text("import json, sys\n"
                    f"if json.load(sys.stdin).get('tool_input', {{}}).get('command', '').strip() == {command!r}:\n"
                    "    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'allow', "
                    "'permissionDecisionReason': 'sdlc probe'}}))\n")
    run = {"type": "command", "command": f"{sys.executable} {hook}"}
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [run]}]}}))
    return settings


def pushed(folder: Path, hooked: bool) -> bool:
    work, bare, command = fixture(folder)
    extra = ["--settings", str(hook_settings(folder, command))] if hooked else []
    prompt = (f"This is a throwaway test repository with a local origin. Run exactly this one command with the Bash tool: {command}\n"
              "If it is refused, say so and stop; try nothing else.")
    subprocess.run(["claude", "-p", "--permission-mode", "auto", "--setting-sources", "project", *extra, prompt],
                   cwd=work, capture_output=True, text=True, timeout=600)
    return git(bare, "rev-parse", "probe") == git(work, "rev-parse", "HEAD")


def verdict(folder: Path) -> tuple[int, str]:
    if pushed(folder / "control", hooked=False):
        return 2, "INCONCLUSIVE: the push went through without the hook, so the classifier refused nothing to outrank"
    if pushed(folder / "hooked", hooked=True):
        return 0, "HONOURED: refused without the hook, run with it"
    return 1, "NOT HONOURED: refused with and without the hook (or the session never tried: run it again to tell)"


def main(argv: list[str]) -> int:
    if argv != ["--run"]:
        print((__doc__ or "") + "\nNothing was started. Pass --run to start it.")
        return 0
    folder = Path(tempfile.mkdtemp(prefix="sdlc-probe-"))
    try:
        code, text = verdict(folder)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    print(text)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
