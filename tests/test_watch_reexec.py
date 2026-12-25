"""The watcher loads new plugin code by itself, and writes the status file. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import types
import unittest
import unittest.mock
from pathlib import Path

import fleetpatch
import fleet_watch
from test_fleet_slices import fleet, make_root


class Ran(Exception):
    """Stands in for the process being replaced."""


class Watched(unittest.TestCase):
    """`watch` run for a few ticks with no sleep, no outside command and execv replaced."""

    def setUp(self) -> None:
        self.root, self.events = make_root(), []
        env = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()})
        env.start()
        self.addCleanup(env.stop)

    def watch(self, commits: list, *, imports: bool = True, ticks: int = 3, tick=None, seen: list | None = None) -> None:
        left, answers = [ticks], list(commits)

        def step(root, last, owed):
            self.events.append("tick")
            if seen is not None:
                seen.append((last, owed))
            left[0] -= 1
            if tick:
                tick()
            return "new|a=x|unread=0", True, left[0] <= 0

        def execv(path, argv):
            self.events.append("execv")
            raise Ran

        with fleetpatch.patch("plugin_commit", side_effect=lambda: answers.pop(0) if len(answers) > 1 else answers[0]), \
                fleetpatch.patch("importable", return_value=imports), fleetpatch.patch("watch_tick", side_effect=step), \
                fleetpatch.patch("watch_signature", return_value="old|a=x|unread=0"), \
                unittest.mock.patch.object(fleet_watch.os, "execv", side_effect=execv), \
                unittest.mock.patch.object(fleet_watch.time, "sleep"):
            try:
                fleet.watch(self.root)
            except Ran:
                pass

    def stored(self) -> Path:
        return self.root / "orchestrator" / "watch.json"


class Reexec(Watched):
    def test_a_new_commit_restarts_once_after_the_tick(self) -> None:
        self.watch(["a", "b"])
        self.assertEqual(self.events, ["tick", "execv"])
        self.assertEqual((json.loads(self.stored().read_text())["last"], json.loads(self.stored().read_text())["owed"]),
                         ("new|a=x|unread=0", True))
        self.assertIn("restart", (self.root / "orchestrator" / "watch.log").read_text())

    def test_no_change_restarts_nothing(self) -> None:
        self.watch(["a"])
        self.assertEqual(self.events, ["tick"] * 3)

    def test_broken_new_code_restarts_nothing(self) -> None:
        self.watch(["a", "b"], imports=False)
        self.assertEqual(self.events, ["tick"] * 3)

    def test_an_unreadable_commit_restarts_nothing(self) -> None:
        self.watch(["a", None])
        self.assertEqual(self.events, ["tick"] * 3)

    def test_a_failed_tick_restarts_too_with_the_state_from_before_it(self) -> None:
        def fail():
            if len(self.events) < 3:  # ends by itself on a watcher that waits for a good tick
                raise RuntimeError("bad read")

        self.watch(["a", "b"], tick=fail)
        self.assertEqual(self.events, ["tick", "execv"])
        stored = json.loads(self.stored().read_text())
        self.assertEqual((stored["last"], stored["owed"]), ("old|a=x|unread=0", False))

    def test_a_fresh_stored_state_is_taken_on_start(self) -> None:
        self.stored().parent.mkdir(exist_ok=True)
        self.stored().write_text(json.dumps({"last": "kept|a=x|unread=1", "owed": True, "at": time.time() - 60}))
        seen: list = []
        self.watch(["a"], ticks=1, seen=seen)
        self.assertEqual(seen, [("kept|a=x|unread=1", True)])

    def test_an_old_stored_state_is_ignored(self) -> None:
        self.stored().parent.mkdir(exist_ok=True)
        self.stored().write_text(json.dumps({"last": "kept|a=x|unread=1", "owed": True, "at": time.time() - 700}))
        seen: list = []
        self.watch(["a"], ticks=1, seen=seen)
        self.assertEqual(seen, [("old|a=x|unread=0", False)])

    def test_the_commit_is_read_fresh_and_the_plugin_imports(self) -> None:
        head = fleet_watch.plugin_commit()
        self.assertTrue(head is None or len(head) == 40)
        self.assertTrue(fleet_watch.importable())


class StatusFile(Watched):
    def module(self, write) -> None:
        patcher = unittest.mock.patch.dict(sys.modules, {"fleet_status": write and types.SimpleNamespace(write=write)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_missing_module_leaves_the_loop_running(self) -> None:
        self.module(None)
        self.watch(["a"])
        self.assertEqual(self.events, ["tick"] * 3)
        self.assertFalse((self.root / "orchestrator" / "watch.log").exists())

    def test_a_failing_write_is_logged_and_the_loop_runs_on(self) -> None:
        def write(root):
            raise RuntimeError("no disk")

        self.module(write)
        self.watch(["a"])
        self.assertEqual(self.events, ["tick"] * 3)
        self.assertIn("no disk", (self.root / "orchestrator" / "watch.log").read_text())

    def test_a_write_that_says_it_failed_is_logged(self) -> None:
        self.module(lambda root: False)
        self.watch(["a"], ticks=1)
        self.assertIn("status", (self.root / "orchestrator" / "watch.log").read_text())

    def test_the_real_module_writes_the_page(self) -> None:
        with fleetpatch.patch("listing_or_none", return_value=[]):
            self.watch(["a"], ticks=1)
        self.assertIn("Checked at", (self.root / "orchestrator" / "status.md").read_text())

    def test_it_is_written_once_per_tick_failed_ones_too(self) -> None:
        written: list = []

        def fail():
            if len(self.events) == 1:
                raise RuntimeError("bad read")

        self.module(written.append)
        self.watch(["a"], tick=fail)
        self.assertEqual(written, [self.root] * 3)


if __name__ == "__main__":
    unittest.main()
