"""An epic can end, nobody is woken for nothing, input is checked. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import io
import os
import signal
import subprocess
import sys
import time
import unittest
import unittest.mock
from pathlib import Path

import fixtures  # noqa: F401  (puts scripts/ on sys.path)
import fleet
import fleetpatch
from test_store_reap import no_sessions, save_done
from test_store_worktree import Hermetic, clone_of, make_fleet


def retire(root: Path, *args: str) -> tuple[int, str]:
    out = io.StringIO()
    with no_sessions(), fleetpatch.patch("session_id", return_value=None), contextlib.redirect_stdout(out):
        code = fleet.retire(root, ["a", *args])
    return code, out.getvalue()


class BothWaysOut(Hermetic):
    """A folder released by retire leaves what one released by the cleanup leaves."""

    def released(self, workspace: str) -> Path:
        root = make_fleet(names=("a",), workspace=workspace)
        repo = clone_of(root, "a")
        save_done(repo)
        (repo / ".env").write_text("secret")
        self.assertEqual(retire(root, "--delete-clone", "--run")[0], 0)
        self.assertFalse(repo.exists())
        return root

    def test_a_done_agent_still_counts_as_done_and_its_saved_state_is_kept(self) -> None:
        for workspace in ("worktree", "clone"):
            with self.subTest(workspace):
                root = self.released(workspace)
                self.assertEqual(fleet.waves(root)["done"], ["a"])
                archive = root / ".sdlc" / "archive" / "a"
                self.assertTrue((archive / "context.md").is_file())
                self.assertEqual((archive / "ignored" / ".env").read_text(), "secret")

    def test_an_unfinished_agent_is_archived_but_does_not_become_done(self) -> None:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"), "blocked")
        self.assertEqual(retire(root, "--force", "--delete-clone", "--run")[0], 0)
        self.assertTrue((root / ".sdlc" / "archive" / "a" / "context.md").is_file())
        self.assertEqual(fleet.waves(root)["done"], [])


class StopsWhenACommandFails(Hermetic):
    def test_a_forced_retire_whose_session_did_not_stop_says_so_and_marks_nothing(self) -> None:
        root = make_fleet(names=("a",))
        out = io.StringIO()
        with no_sessions(), fleetpatch.patch("session_id", return_value="0" * 36), \
                fleetpatch.patch("stop_and_wait", return_value=False), contextlib.redirect_stdout(out):
            code = fleet.retire(root, ["a", "--force", "--run"])
        self.assertEqual((code, fleet.retired(root)), (1, set()))
        self.assertIn("did not stop", out.getvalue())

    def test_retiring_oneself_releases_and_records_before_it_asks_to_be_stopped(self) -> None:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"))
        seen = []
        real = subprocess.Popen

        def popen(command, *args, **kwargs):
            if command[:2] != ["sh", "-c"]:
                return real(command, *args, **kwargs)
            seen.append((clone_of(root, "a").exists(), fleet.retired(root)))
            return unittest.mock.Mock()

        with no_sessions(), fleetpatch.patch("session_id", return_value="0" * 36), \
                unittest.mock.patch.dict(os.environ, {"SDLC_AGENT_NAME": "a"}), \
                unittest.mock.patch.object(subprocess, "Popen", side_effect=popen), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fleet.retire(root, ["a", "--delete-clone", "--run"]), 0)
        self.assertEqual(seen, [(False, {"a"})])

    def reset(self, broken: str, listed: list) -> tuple[Path, str]:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"), "in-progress")
        real, spec = subprocess.run, fleet.load_fleet(root)

        def run(command, *args, **kwargs):
            said = " ".join(map(str, command))
            if broken in said:
                return subprocess.CompletedProcess(command, 1, "", "fatal: broken")
            if command[0] == "claude":
                return subprocess.CompletedProcess(command, 0, "", "")
            return real(command, *args, **kwargs)

        with fleetpatch.patch("listing_or_none", return_value=listed), fleetpatch.patch("listed_sessions", return_value=listed), \
                fleetpatch.patch("session_id", return_value="0" * 36), fleetpatch.patch("stop_and_wait", return_value=True), \
                unittest.mock.patch.object(subprocess, "run", side_effect=run), self.assertRaises(SystemExit) as refused:
            fleet.reset_run(root, spec["agents"][0], spec)
        return root, str(refused.exception)

    def test_a_reset_whose_fetch_fails_changes_nothing(self) -> None:
        root, said = self.reset("fetch -q origin", [])
        self.assertIn("could not be fetched", said)
        self.assertTrue((clone_of(root, "a") / ".sdlc" / "context.md").is_file())

    def test_a_reset_whose_switch_fails_says_so_and_pauses(self) -> None:
        root, said = self.reset("switch -f", [])
        self.assertIn("switch", said)
        self.assertIn("a", fleet.held(root))

    def test_a_reset_whose_session_cannot_be_removed_says_so_and_pauses(self) -> None:
        root, said = self.reset("claude rm", [{"sessionId": "0" * 36, "name": "sdlc/epic/a"}])
        self.assertIn("claude rm", said)
        self.assertIn("a", fleet.held(root))
        self.assertTrue((clone_of(root, "a") / ".sdlc" / "context.md").is_file())


def gone(pid: int) -> bool:
    """No such process, or one that has ended and is only waiting to be collected."""
    said = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False).stdout.strip()
    return not said or said.startswith("Z")


class Shells(Hermetic):
    """A stand-in session: it starts one shell in a group of its own and one process in the session's group."""

    SESSION = ("import subprocess, time\n"
               "shell = subprocess.Popen(['sh', '-c', 'sleep 300 & echo $!; wait'], start_new_session=True, stdout=subprocess.PIPE, text=True)\n"
               "beside = subprocess.Popen(['sleep', '300'])\n"
               "print(shell.pid, shell.stdout.readline().strip(), beside.pid, flush=True)\n"
               "time.sleep(300)\n")

    def setUp(self) -> None:
        super().setUp()
        import fleet_shells

        self.shells = fleet_shells
        self.session = subprocess.Popen([sys.executable, "-c", self.SESSION], start_new_session=True, stdout=subprocess.PIPE, text=True)
        self.said = self.session.stdout
        assert self.said
        self.leader, self.child, self.beside = map(int, self.said.readline().split())
        self.addCleanup(self.tidy)

    def tidy(self) -> None:
        for group in (self.session.pid, self.leader):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(group, signal.SIGKILL)
        self.session.wait()
        self.said.close()

    def found(self) -> dict:
        found = self.shells.of_session(self.session.pid)
        assert found is not None
        return found

    def stop_session(self) -> None:
        self.session.kill()
        self.session.wait()

    def test_the_sessions_shells_and_their_children_end_and_nothing_else_does(self) -> None:
        other = subprocess.Popen(["sleep", "300"], start_new_session=True)
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        found = self.found()
        self.assertEqual(sorted(found), [self.leader])
        self.stop_session()
        self.assertEqual(self.shells.end(found), ([self.leader], []))
        self.assertTrue(gone(self.leader) and gone(self.child))
        self.assertFalse(gone(self.beside), "the session's own group is not ours to end")
        self.assertIsNone(other.poll())

    def test_a_group_that_cannot_be_proven_the_same_is_left_and_named(self) -> None:
        stale = {group: {(pid, "another time") for pid, _ in members} for group, members in self.found().items()}
        self.assertEqual(self.shells.end(stale), ([], [self.leader]))
        self.assertFalse(gone(self.child))

    def test_no_process_list_or_no_such_session_proves_nothing(self) -> None:
        with unittest.mock.patch.object(self.shells, "probe", return_value=None):
            self.assertIsNone(self.shells.of_session(self.session.pid))
        self.stop_session()
        self.assertIsNone(self.shells.of_session(self.session.pid))

    def test_the_group_of_the_caller_is_never_ended(self) -> None:
        with unittest.mock.patch.object(self.shells.os, "getpgrp", return_value=self.leader):
            self.assertEqual(self.shells.of_session(self.session.pid), {})

    def retire_session(self, row: dict) -> str:
        root = make_fleet(names=("a",))
        out = io.StringIO()
        with no_sessions(), fleetpatch.patch("session_id", return_value="0" * 36), fleetpatch.patch("session_row", return_value=row), \
                fleetpatch.patch("stop_and_wait", side_effect=lambda *a: self.stop_session() or True), contextlib.redirect_stdout(out):
            self.assertEqual(fleet.retire(root, ["a", "--force", "--run"]), 0)
        return out.getvalue()

    def test_retire_ends_them_after_the_session_stopped(self) -> None:
        self.assertIn(f"ended {self.leader}", self.retire_session({"pid": self.session.pid}))
        deadline = time.time() + 10
        while not gone(self.child) and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(gone(self.child))

    def test_retire_of_a_session_with_no_process_says_that_none_were_ended(self) -> None:
        self.assertIn("none were ended", self.retire_session({}))
        self.assertFalse(gone(self.child))


if __name__ == "__main__":
    unittest.main()
