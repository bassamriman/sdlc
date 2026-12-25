"""An agent blocked on a human for over 10 minutes notifies the owner once, naming the session to open. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

from test_fleet_slices import clone_dir, fleet, make_root
import fleetpatch  # noqa: E402
import fleet_sessions  # noqa: E402
import fleet_state  # noqa: E402
import trust  # noqa: E402

SID = "bbbbbbbb-1111-2222-3333-444444444444"


def waiting_row(**extra) -> dict:
    return {"sessionId": SID, "id": SID[:8], "name": "sdlc/epic/api", "status": "waiting", "waitingFor": "permission prompt", "state": "blocked", **extra}


class StallAlarm(unittest.TestCase):
    def alarms(self, row: dict, quiet: float | None, root=None, repeat: int = 1) -> list[str]:
        root = root or make_root()
        said: list[str] = []
        with fleetpatch.patch("quiet_seconds", return_value=quiet), \
                fleetpatch.patch("tell_owner", side_effect=lambda _root, text: said.append(text)), \
                fleetpatch.patch("active", return_value=["api"]):
            for _ in range(repeat):
                fleet.stall_alarms(root, [row])
        return said

    def test_waiting_over_ten_minutes_names_the_session_and_what_it_waits_for(self) -> None:
        said = self.alarms(waiting_row(), 700)
        self.assertEqual(len(said), 1)
        self.assertIn("sdlc/epic/api", said[0])
        self.assertIn("permission prompt", said[0])

    def test_waiting_under_ten_minutes_is_quiet(self) -> None:
        self.assertEqual(self.alarms(waiting_row(), 120), [])

    def test_the_same_stall_is_announced_once(self) -> None:
        self.assertEqual(len(self.alarms(waiting_row(), 700, repeat=3)), 1)

    def test_a_busy_session_with_recent_output_is_not_a_stall(self) -> None:
        self.assertEqual(self.alarms(waiting_row(status="busy"), 120), [])

    def test_a_session_without_a_job_record_is_not_a_stall(self) -> None:
        self.assertEqual(self.alarms(waiting_row(), None), [])

    def test_an_empty_listing_tells_nobody_and_forgets_nothing(self) -> None:
        root = make_root()
        self.alarms(waiting_row(), 700, root=root)
        said = self.alarms(waiting_row(), 700, root=root)  # already told
        with fleetpatch.patch("active", return_value=["api"]):
            self.assertEqual(fleet.stall_alarms(root, []), [])
        self.assertEqual((said, self.alarms(waiting_row(), 700, root=root)), ([], []))

    def test_a_row_without_ids_has_no_quiet_time(self) -> None:
        self.assertIsNone(fleet.quiet_seconds({"sessionId": None}))

    def test_the_watcher_tick_checks_for_stalls(self) -> None:
        root = make_root()
        with fleetpatch.patch("stall_alarms") as alarms, \
                fleetpatch.patch("listed_sessions", return_value=[]), \
                fleetpatch.patch("watch_signature", return_value="s|a=x|unread=0"):
            fleet.watch_tick(root, "s|a=x|unread=0", False)
        alarms.assert_called_once()

    def test_tell_owner_logs_even_without_a_desktop(self) -> None:
        root = make_root()
        with unittest.mock.patch.object(fleet.shutil, "which", return_value=None):
            fleet.tell_owner(root, "open it")
        self.assertIn("open it", (root / "orchestrator" / "stalls.log").read_text())


def hanging_programs() -> str:
    """A PATH folder whose gh and claude never answer, and whose git never answers ls-remote or fetch."""
    bin_dir = Path(tempfile.mkdtemp())
    git = shutil.which("git")
    scripts = {"git": f'case "$*" in *ls-remote*|*fetch*) exec sleep 20;; esac\nexec {git} "$@"',
               "gh": "exec sleep 20", "claude": "exec sleep 20"}
    for name, body in scripts.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_dir / name).chmod(0o755)
    return str(bin_dir)


class NothingHangsTheWatcher(unittest.TestCase):
    """Each outside command the watcher runs has a time limit, and a timeout reads as the unknown answer."""

    def setUp(self) -> None:
        self.root = make_root()
        clone_dir(self.root)
        self.repo = fleet.repo_dir(self.root, fleet.load_fleet(self.root)["agents"][0])
        env = {"PATH": hanging_programs() + os.pathsep + os.environ["PATH"], "SDLC_DATA_DIR": tempfile.mkdtemp()}
        limits = ("LS_REMOTE_LIMIT", "PR_VIEW_LIMIT", "FETCH_LIMIT", "STOP_LIMIT", "RESUME_LIMIT", "LAUNCH_LIMIT")
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        for patcher in [unittest.mock.patch.dict(os.environ, env), *(fleetpatch.patch(limit, 1) for limit in limits)]:
            stack.enter_context(patcher)
        fleet_state.hung.clear()
        self.addCleanup(fleet_state.hung.clear)
        self.began = time.monotonic()

    def tearDown(self) -> None:
        self.assertLess(time.monotonic() - self.began, 10)

    def test_a_hung_ls_remote_is_no_base_tip(self) -> None:
        self.assertIsNone(fleet.base_sha(self.root, fleet.load_fleet(self.root)))

    def test_a_hung_gh_pr_view_is_no_answer(self) -> None:
        self.assertIsNone(fleet.pr_merged(self.repo, "https://github.com/o/r/pull/1"))

    def test_a_hung_fetch_is_not_landed(self) -> None:
        with fleetpatch.patch("pr_merged", return_value=None):
            self.assertFalse(fleet.landed(self.root, "api"))

    def test_a_command_that_hung_is_not_asked_again_in_the_same_tick(self) -> None:
        with unittest.mock.patch.object(fleet_state.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)) as run, \
                fleetpatch.patch("pr_merged", wraps=fleet_state.pr_merged):
            self.assertEqual([fleet.landed(self.root, "api"), fleet.landed(self.root, "api")], [False, False])
        self.assertEqual(run.call_count, 1)  # the fetch; no PR is recorded, so gh is not asked
        with unittest.mock.patch.object(fleet_state.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)) as run:
            answers = [fleet.pr_merged(self.repo, "u"), fleet.pr_merged(self.repo, "u")]
        self.assertEqual((answers, run.call_count), ([None, None], 1))

    def test_a_new_tick_asks_again(self) -> None:
        fleet_state.hung.update({"gh", "fetch"})
        with fleetpatch.patch("watch_signature", return_value="s|a=x|unread=0"), fleetpatch.patch("listed_sessions", return_value=[]), \
                fleetpatch.patch("retry_owed"):
            fleet.watch_tick(self.root, "s|a=x|unread=0", False)
        self.assertEqual(fleet_state.hung, set())

    def test_a_hung_claude_stop_is_not_stopped(self) -> None:
        with fleetpatch.patch("session_id", return_value=SID), fleetpatch.patch("session_row", return_value=None):
            self.assertFalse(fleet.stop_and_wait(self.root, "api"))

    def test_a_hung_resume_is_a_failed_wake_that_is_not_repeated_at_once(self) -> None:
        with fleetpatch.patch("session_state", return_value="stopped"), fleetpatch.patch("confirm_gone", return_value=True), \
                fleetpatch.patch("listed_sessions", return_value=[]), \
                fleetpatch.patch("wake_command", return_value="cd . && claude --resume x --bg text"):
            self.assertEqual(fleet_sessions.attempt_wake(self.root, "api", "text"), "failed")
            self.assertEqual(fleet_sessions.attempt_wake(self.root, "api", "text"), "cooldown")

    def test_a_hung_launch_counts_as_maybe_started(self) -> None:
        with fleetpatch.patch("launch_command", return_value="claude --bg x"), fleetpatch.patch("refused_launch", return_value=False), \
                fleetpatch.patch("refuse_second", return_value=None), unittest.mock.patch.object(trust, "refusal", return_value=None):
            self.assertEqual(fleet.launch_new(self.root, ["api"], run=True), [])
        self.assertTrue(fleet.recently_launched(self.root, "api"))

    def test_a_hung_claude_stop_leaves_the_session_for_the_next_step(self) -> None:
        with fleetpatch.patch("prune_victims", return_value=[SID[:8]]):
            self.assertEqual(fleet.prune(self.root, finished=False, run=True)["pruned"], [])

    def test_a_first_read_without_a_base_tip_is_not_a_change(self) -> None:
        with fleetpatch.patch("watch_signature", return_value="abc|api=x|unread=0"), fleetpatch.patch("listed_sessions", return_value=[]), \
                fleetpatch.patch("watch_step") as step:
            last, _, _ = fleet.watch_tick(self.root, "None|api=x|unread=0", False)
        step.assert_not_called()
        self.assertEqual(last, "abc|api=x|unread=0")

    def test_an_unknown_base_tip_is_not_a_change(self) -> None:
        with fleetpatch.patch("watch_signature", return_value="None|api=x|unread=0"), fleetpatch.patch("listed_sessions", return_value=[]), \
                fleetpatch.patch("watch_step") as step:
            last, _, _ = fleet.watch_tick(self.root, "abc|api=x|unread=0", False)
        step.assert_not_called()
        self.assertEqual(last, "abc|api=x|unread=0")


if __name__ == "__main__":
    unittest.main()
