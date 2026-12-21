"""The three 'to verify' feedback items, each pinned by a test. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_0hermetic  # noqa: F401  (no telemetry reaches the real home)

from test_fleet_slices import ROOT, clone_dir, fleet, make_root
import fleetpatch  # noqa: E402

PR = "https://github.com/o/r/pull/9"


class LaunchKeepsOpenSessions(unittest.TestCase):
    """11-20: 'starting a new agent seems to kill open sessions'. Launching only runs the agent's own claude --bg."""

    def test_launching_runs_nothing_that_stops_or_removes_a_session(self) -> None:
        root = make_root()
        with unittest.mock.patch.object(fleet.subprocess, "run") as ran, fleetpatch.patch("listing_or_none", return_value=[]):
            ran.return_value.returncode = 0
            fleet.launch_new(root, ["api"], run=True)
        words = [" ".join(map(str, c.args[0])) if isinstance(c.args[0], list) else c.args[0] for c in ran.call_args_list]
        self.assertTrue(any("claude --bg" in w for w in words), words)
        self.assertFalse([w for w in words if "claude stop" in w or "claude rm" in w], words)

    def test_prune_never_touches_a_session_waiting_on_a_human(self) -> None:
        root = make_root()
        rows = [{"sessionId": "a" * 36, "id": "aaaaaaaa", "name": "sdlc/epic/api", "status": "waiting", "state": "blocked"},
                {"sessionId": "b" * 36, "id": "bbbbbbbb", "name": "sdlc/epic/api", "status": "idle", "state": "done", "startedAt": 5}]
        fleet._store(fleet.sessions_file(root), {"api": "b" * 36})
        with fleetpatch.patch("listed_sessions", return_value=rows):
            self.assertEqual(fleet.prune_victims(root, finished=False), [])


class DoneWithOpenFollowUp(unittest.TestCase):
    """12-05: an epic read done while an agent's follow-up PR was open."""

    def status(self, *, merged: bool, pr: str | None = PR, closed: bool = False) -> str:
        root = make_root()
        d = clone_dir(root)
        (d / "context.md").write_text("**Status**: done\n")
        if pr:
            (d / "state.json").write_text(json.dumps({"pr_url": pr}))
        agent = fleet.load_fleet(root)["agents"][0]
        with fleetpatch.patch("pr_is_open", return_value=not merged and not closed):
            return fleet.read_status(root, agent)["status"]

    def test_done_with_an_unmerged_follow_up_pr_is_pr_open(self) -> None:
        self.assertEqual(self.status(merged=False), "pr-open")

    def test_done_with_a_closed_unmerged_pr_stays_done(self) -> None:
        self.assertEqual(self.status(merged=False, closed=True), "done")

    def test_done_with_its_pr_merged_stays_done(self) -> None:
        self.assertEqual(self.status(merged=True), "done")

    def test_done_without_any_pr_stays_done(self) -> None:
        self.assertEqual(self.status(merged=False, pr=None), "done")


class ChainedCommitDenial(unittest.TestCase):
    """12-05: a hook denial blocks the whole chained command, so its git add never ran. That is inherent to PreToolUse; the message must say so."""

    def deny(self, command: str) -> str:
        env = {**os.environ, "SDLC_GATE": "", "SDLC_GATES": "commit=check"}
        env.pop("SDLC_GATE")
        event = json.dumps({"tool_input": {"command": command}, "cwd": str(ROOT)})
        out = subprocess.run([sys.executable, str(ROOT / "scripts" / "guard.py")], input=event, capture_output=True, text=True, env=env)
        self.assertEqual(out.returncode, 2, out.stderr)
        return out.stderr

    def test_a_denied_chain_says_nothing_in_it_ran_and_to_run_the_add_alone(self) -> None:
        message = self.deny("git add -A && git commit -m wip")
        self.assertIn("nothing in this command ran", message)
        self.assertIn("git add", message)

    def test_a_plain_commit_does_not_get_the_chain_hint(self) -> None:
        self.assertNotIn("nothing in this command ran", self.deny("git commit -m wip"))


if __name__ == "__main__":
    unittest.main()
