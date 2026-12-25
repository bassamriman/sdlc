"""The watcher loads new plugin code by itself, and writes the status file. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import subprocess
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
        self.command: list = []
        env = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()})
        env.start()
        self.addCleanup(env.stop)

    def watch(self, commits: list, *, imports: bool = True, ticks: int = 3, tick=None, seen: list | None = None,
              execv_fails: bool = False) -> None:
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
            self.command = [path, *argv]
            if execv_fails:
                raise OSError("no exec")
            raise Ran

        with fleetpatch.patch("plugin_commit", side_effect=lambda: answers.pop(0) if len(answers) > 1 else answers[0]), \
                fleetpatch.patch("importable", return_value=imports), fleetpatch.patch("checkout_refusal", return_value=None), \
                fleetpatch.patch("watch_tick", side_effect=step), fleetpatch.patch("listing_or_none", return_value=[]), \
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

    def test_it_restarts_into_the_watch_verb(self) -> None:
        self.watch(["a", "b"])
        fleet_py = str(fleet_watch.SCRIPTS / "fleet.py")
        self.assertEqual(self.command, [sys.executable, sys.executable, fleet_py, "watch"])

    def test_a_restart_that_fails_is_logged_and_the_watch_goes_on(self) -> None:
        self.watch(["a", "b"], execv_fails=True)
        self.assertEqual(self.events, ["tick", "execv"] * 2 + ["tick"])
        self.assertIn("no exec", (self.root / "orchestrator" / "watch.log").read_text())

    def test_a_commit_unreadable_at_the_start_is_taken_from_the_first_answer(self) -> None:
        self.watch([None, "a", "a", "b"])
        self.assertEqual(self.events, ["tick", "tick", "execv"])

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


def git(folder: Path, *args: str) -> None:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *who, *args], cwd=folder, check=True, capture_output=True)


class CheckoutGuard(unittest.TestCase):
    """New code is restarted into only from a clean checkout whose commit is on the remote's default branch."""

    def setUp(self) -> None:
        top = Path(tempfile.mkdtemp())
        git(top, "init", "-q", "--bare", "up.git")
        git(top, "clone", "-q", "up.git", "plugin")
        self.plugin = top / "plugin"
        (self.plugin / "scripts").mkdir()
        (self.plugin / "scripts" / "a.py").write_text("A = 1\n")
        git(self.plugin, "add", ".")
        git(self.plugin, "commit", "-qm", "one")
        git(self.plugin, "push", "-q", "-u", "origin", "HEAD")
        git(self.plugin, "remote", "set-head", "origin", "--auto")
        patcher = unittest.mock.patch.object(fleet_watch, "SCRIPTS", self.plugin / "scripts")
        patcher.start()
        self.addCleanup(patcher.stop)

    def refused(self) -> str:
        return fleet_watch.checkout_refusal(str(fleet_watch.plugin_commit())) or ""

    def test_a_clean_published_commit_is_accepted(self) -> None:
        self.assertEqual(self.refused(), "")

    def test_a_commit_behind_the_default_branch_is_accepted(self) -> None:
        git(self.plugin, "commit", "-qm", "two", "--allow-empty")
        git(self.plugin, "push", "-q")
        git(self.plugin, "reset", "-q", "--hard", "HEAD~1")
        self.assertEqual(self.refused(), "")

    def test_a_dirty_tree_is_refused(self) -> None:
        (self.plugin / "scripts" / "a.py").write_text("A = 2\n")
        self.assertIn("uncommitted", self.refused())

    def test_an_untracked_file_is_refused_even_when_status_hides_them(self) -> None:
        git(self.plugin, "config", "status.showUntrackedFiles", "no")
        (self.plugin / "scripts" / "b.py").write_text("B = 1\n")
        self.assertIn("uncommitted", self.refused())

    def test_a_pushed_feature_branch_is_refused(self) -> None:
        git(self.plugin, "checkout", "-q", "-b", "feature")
        git(self.plugin, "commit", "-qm", "two", "--allow-empty")
        git(self.plugin, "push", "-q", "-u", "origin", "feature")
        self.assertIn("default branch", self.refused())

    def test_a_missing_default_branch_ref_is_refused(self) -> None:
        git(self.plugin, "remote", "set-head", "origin", "--delete")
        self.assertIn("refs/remotes/origin/HEAD is missing", self.refused())

    def test_a_local_commit_ahead_of_the_default_branch_is_refused(self) -> None:
        git(self.plugin, "commit", "-qm", "two", "--allow-empty")
        self.assertIn("default branch", self.refused())

    def test_git_that_does_not_answer_refuses(self) -> None:
        commit = str(fleet_watch.plugin_commit())
        with unittest.mock.patch.object(fleet_watch.subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 30)):
            self.assertIsNotNone(fleet_watch.checkout_refusal(commit))


class Importable(unittest.TestCase):
    def test_code_that_does_not_import_is_refused(self) -> None:
        folder = Path(tempfile.mkdtemp())
        (folder / "fleet.py").write_text("def half(:\n")
        with unittest.mock.patch.object(fleet_watch, "SCRIPTS", folder):
            self.assertFalse(fleet_watch.importable())

    def test_git_or_python_that_hangs_gives_the_unknown_answer(self) -> None:
        with unittest.mock.patch.object(fleet_watch.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)):
            self.assertEqual((fleet_watch.plugin_commit(), fleet_watch.importable()), (None, False))


class RefusedCommit(Watched):
    def test_it_is_logged_once_per_commit_not_once_per_tick(self) -> None:
        self.watch(["a", "b"], imports=False, ticks=4)
        log = (self.root / "orchestrator" / "watch.log").read_text()
        self.assertEqual((log.count("not restarting"), "does not import" in log), (1, True))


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


class FirstSweep(Watched):
    def test_the_watcher_sweeps_merges_itself_until_a_ledger_exists(self) -> None:
        import merges

        with fleetpatch.patch("log_merges") as swept:
            self.watch(["a"], ticks=2)
            self.assertEqual(swept.call_count, 2)
            merges.ledger(self.root).parent.mkdir(exist_ok=True)
            merges.ledger(self.root).write_text("{}")
            self.watch(["a"], ticks=2)
        self.assertEqual(swept.call_count, 2)


if __name__ == "__main__":
    unittest.main()
