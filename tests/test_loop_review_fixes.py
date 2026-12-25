"""Behaviour the review asked for: reasons carry no paths, each wake result and git layout is covered."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import events
import fleet_delivery
import fleet_sessions
import record
import scan

URL = "https://github.com/o/r/pull/9"


class ReasonTests(unittest.TestCase):
    def test_paths_from_the_command_are_not_kept(self) -> None:
        cases = {
            "sdlc fleet: command writes or changes git state outside the workspace: /Users/me/other; denied": "sdlc fleet: command writes or changes git state outside the workspace",
            "sdlc fleet: write outside workspace /Users/me/ws or to a protected file denied: /etc/x": "sdlc fleet: write outside workspace <path> or to a protected file denied",
            "sdlc: commit gate could not run (no such file /Users/me/x); fix the repo": "sdlc: commit gate could not run",
            "sdlc: confirm push": "sdlc: confirm push",
        }
        for reason, kept in cases.items():
            self.assertEqual(events.short(reason), kept, reason)

    def test_a_denial_with_no_tool_input_still_logs(self) -> None:
        self.assertEqual(events.lifecycle({"hook_event_name": "PermissionDenied", "tool_name": "X", "tool_input": None})["sig"], "")


class Logged(unittest.TestCase):
    def setUp(self) -> None:
        self.data, self.root = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        (self.data / "telemetry.on").touch()
        (self.root / ".sdlc").mkdir()
        spec = {"name": "e", "agents": [{"name": n, "repo": "r.git"} for n in ("api", "web")]}
        (self.root / ".sdlc" / "fleet.json").write_text(json.dumps(spec))
        patch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": str(self.data)})
        patch.start()
        self.addCleanup(patch.stop)


class WakeResultTests(Logged):
    def result(self, state: str, *, command: str | None = "true", held: bool = False, stopped: bool = True, out: str = "") -> str:
        ran = subprocess.CompletedProcess("", 0, out, "")
        with unittest.mock.patch.multiple(fleet_sessions, held=lambda r: {"api"} if held else set(), session_state=lambda r, n: state,
                                          wake_command=lambda r, n, t: command, stop_and_wait=lambda r, n: stopped, confirm_gone=lambda r, n: True), \
                unittest.mock.patch.object(fleet_sessions.subprocess, "run", return_value=ran), \
                unittest.mock.patch.object(fleet_delivery, "overdue", return_value="unread too long"), \
                unittest.mock.patch.object(fleet_delivery, "tell_forked"):
            return fleet_sessions.attempt_wake(self.root, "api", "x")

    def test_every_way_a_wake_ends_has_its_own_name(self) -> None:
        self.assertEqual(self.result("idle", held=True), "held")
        self.assertEqual(self.result("absent"), "absent")
        self.assertEqual(self.result("idle", command=None), "no-command")
        self.assertEqual(self.result("idle", stopped=False), "not-stopped")
        self.assertEqual(self.result("stopped", out="started a copy as abc123"), "forked")


class CommitOfTests(unittest.TestCase):
    SHA = "0123456789abcdef0123"

    def tree(self, files: dict) -> Path:
        base = Path(tempfile.mkdtemp())
        for name, text in files.items():
            (base / name).parent.mkdir(parents=True, exist_ok=True)
            (base / name).write_text(text)
        return base

    def test_detached_packed_and_worktree_checkouts(self) -> None:
        detached = self.tree({".git/HEAD": self.SHA})
        packed = self.tree({".git/HEAD": "ref: refs/heads/m\n", ".git/packed-refs": f"{self.SHA} refs/heads/m\n"})
        worktree = self.tree({"wt/.git": "gitdir: ../main/worktrees/wt\n", "main/worktrees/wt/HEAD": "ref: refs/heads/m\n",
                              "main/worktrees/wt/commondir": "../..\n", "main/refs/heads/m": self.SHA + "\n"}) / "wt"
        for root in (detached, packed, worktree):
            self.assertEqual(record.commit_of(root), self.SHA[:12], root)


class RuleTests(unittest.TestCase):
    def test_the_slice_plan_and_density_findings_have_ids(self) -> None:
        dense = scan.comment_findings(["# why, because x"] * 30 + ["x = 1"] * 20, "#")
        items = ["slice: 300 uncommitted lines in 9 files; run /sdlc:why", "plan: a.py is not in .sdlc/plan.md files", *dense]
        self.assertEqual({scan.rule_name(i) for i in items}, {"slice", "plan-drift", "comment-density"})


if __name__ == "__main__":
    unittest.main()
