"""Fleet operations: watcher, busy-agent inbox, pause, agents table, check slots. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import os
import unittest
import unittest.mock

from test_fleet_slices import bus, fleet, make_root


def watch_ticks(root, ticks: int) -> None:
    """Run the watcher for a number of sleeps, then interrupt it."""
    left = iter(range(ticks))

    def nap(_):
        if next(left, None) is None:
            raise KeyboardInterrupt

    with unittest.mock.patch.object(fleet.time, "sleep", side_effect=nap):
        try:
            fleet.watch(root)
        except KeyboardInterrupt:
            pass


class Watcher(unittest.TestCase):
    def test_an_error_in_one_iteration_is_logged_and_the_watcher_keeps_going(self) -> None:
        root = make_root()
        seen = iter([RuntimeError("boom at start"), "a|x|unread=0", ValueError("boom later"), "b|x|unread=0"])
        calls = []

        def signature(_):
            calls.append(1)
            value = next(seen)
            if isinstance(value, Exception):
                raise value
            return value

        with unittest.mock.patch.object(fleet, "watch_signature", side_effect=signature), unittest.mock.patch.object(fleet, "orchestrate", return_value={}), \
                unittest.mock.patch.object(fleet, "wake_now", return_value=True):
            watch_ticks(root, 3)
        self.assertEqual(len(calls), 4)
        log = (root / bus.ORCHESTRATOR / "watch.log").read_text()
        self.assertIn("boom at start", log)
        self.assertIn("boom later", log)

    def test_the_watcher_ends_when_the_fleet_is_gone(self) -> None:
        root = make_root()
        (root / ".sdlc" / "fleet.json").unlink()
        with unittest.mock.patch.object(fleet.time, "sleep", side_effect=[None, AssertionError("still looping")]):
            self.assertEqual(fleet.watch(root), 0)

    def step(self, root, *, run: bool, done: bool) -> int:
        current = {"epic": "epic", "ready": [], "blocked": {}, "running": [], "done": ["api"] if done else []}
        with unittest.mock.patch.object(fleet, "waves", return_value=current), unittest.mock.patch.object(fleet, "base_moved", return_value=None), \
                unittest.mock.patch.object(fleet, "prune", return_value={}), unittest.mock.patch.object(fleet, "start_watch") as start:
            fleet.orchestrate(root, run=run)
        return start.call_count

    def test_orchestrate_run_restarts_the_watcher_until_the_epic_is_done(self) -> None:
        root = make_root()
        self.assertEqual(self.step(root, run=True, done=False), 1)
        self.assertEqual(self.step(root, run=False, done=False), 0)
        self.assertEqual(self.step(root, run=True, done=True), 0)

    def test_status_says_whether_the_watcher_is_alive(self) -> None:
        root = make_root()
        pid_file = root / bus.ORCHESTRATOR / "watch.pid"
        pid_file.parent.mkdir()
        with unittest.mock.patch.object(fleet, "listed_sessions", return_value=[]):
            self.assertEqual(fleet.status_report(root)["watcher"], "dead")
            pid_file.write_text(str(os.getpid()))
            self.assertEqual(fleet.status_report(root)["watcher"], "alive")
            pid_file.write_text("999999999")
            self.assertEqual(fleet.status_report(root)["watcher"], "dead")
