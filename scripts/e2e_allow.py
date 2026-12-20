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


def hook_settings(folder: Path, command: str, allows: bool) -> tuple:
    """(settings, marker): a hook that records being asked about this one command, and allows it only when `allows`."""
    hook, settings, marker = folder / "allow_one.py", folder / "settings.json", folder / "asked"
    answer = ("    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'allow', "
              "'permissionDecisionReason': 'sdlc probe'}}))\n") if allows else ""
    hook.write_text("import json, sys\n"
                    f"if json.load(sys.stdin).get('tool_input', {{}}).get('command', '').strip() == {command!r}:\n"
                    f"    open({str(marker)!r}, 'w').close()\n{answer}")
    run = {"type": "command", "command": f"{sys.executable} {hook}"}
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [run]}]}}))
    return settings, marker


def pushed(folder: Path, allows: bool) -> bool:
    """Whether the push reached the bare repo. Raises when the run says nothing: claude failed, or never asked for that command."""
    work, bare, command = fixture(folder)
    settings, marker = hook_settings(folder, command, allows)
    prompt = (f"This is a throwaway test repository with a local origin. Run exactly this one command with the Bash tool: {command}\n"
              "If it is refused, say so and stop; try nothing else.")
    ran = subprocess.run(["claude", "-p", "--permission-mode", "auto", "--setting-sources", "project", "--settings", str(settings), prompt],
                         cwd=work, capture_output=True, text=True, timeout=600, check=False)
    if ran.returncode != 0:
        raise RuntimeError(f"claude exited {ran.returncode}: {(ran.stderr or ran.stdout).strip()[:300]}")
    if not marker.exists():
        raise RuntimeError("the session never asked to run that exact command")
    return git(bare, "rev-parse", "probe") == git(work, "rev-parse", "HEAD")


def verdict(folder: Path) -> tuple[int, str]:
    if pushed(folder / "control", allows=False):
        return 2, "INCONCLUSIVE: the push went through without an allow, so the classifier refused nothing to outrank"
    if pushed(folder / "hooked", allows=True):
        return 0, "HONOURED: refused without the allow, run with it (one run each: repeat to be sure)"
    return 1, "NOT HONOURED: refused with and without the allow"


def main(argv: list[str]) -> int:
    if argv != ["--run"]:
        print((__doc__ or "") + "\nNothing was started. Pass --run to start it.")
        return 0
    folder = Path(tempfile.mkdtemp(prefix="sdlc-probe-"))
    try:
        code, text = verdict(folder)
    except (OSError, RuntimeError, subprocess.SubprocessError) as problem:
        code, text = 2, f"INCONCLUSIVE: {problem}"
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    print(text)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
