"""A test run leaves nothing in the temporary folder; what a killed run left, the next run removes and nothing else. Python 3.9+."""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

# isort: off
import test_0hermetic  # noqa: F401  (a lone run of this module gets the scratch HOME; puts scripts/ on the path)

import fleet_disk
import fleet_status_waits
# isort: on

TESTS = Path(__file__).resolve().parent
NAME = "sdlc-tests-{}-abcd1234"
# leaves a folder behind itself and one from a program it starts, a read-only file, and then ends as told
LEAVES = """
import os, subprocess, sys, tempfile
{first}
left = tempfile.mkdtemp()
os.chmod(tempfile.mkstemp(dir=left)[1], 0o400)
os.chmod(left, 0o500)
subprocess.run([sys.executable, "-c", "import tempfile; tempfile.mkdtemp()"], check=True)
print("ready", flush=True)
{then}
"""


class Runs(unittest.TestCase):
    def setUp(self) -> None:
        self.fresh_base()

    def fresh_base(self) -> None:
        """A temporary folder no earlier case has left anything in."""
        self.base = Path(tempfile.mkdtemp()).resolve()

    def start(self, then: str = "", first: str = "import test_0hermetic") -> subprocess.Popen:
        """A run of its own, told the temporary folder as the computer would tell it."""
        env = {**os.environ, "TMPDIR": str(self.base), "PYTHONPATH": str(TESTS), "PYTHONDONTWRITEBYTECODE": "1"}
        run = subprocess.Popen([sys.executable, "-c", LEAVES.format(first=first, then=then)], env=env, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(run.communicate)
        self.addCleanup(run.kill)
        return run

    def ready(self, run: subprocess.Popen) -> None:
        assert run.stdout
        self.assertEqual(run.stdout.readline(), "ready\n", "the run did not start")

    def finished(self, run: subprocess.Popen) -> None:
        """To its end, having got as far as making its folders: a run that crashed at the start would leave nothing too."""
        out, err = run.communicate(timeout=60)
        self.assertTrue(out.startswith("ready\n"), err)

    def ends(self, run: subprocess.Popen) -> int:
        try:
            return run.wait(timeout=60)
        except subprocess.TimeoutExpired:
            run.kill()
            self.fail("the run was still there 60 s after the signal")

    def left(self) -> list:
        return sorted(os.listdir(self.base))


class NothingLeft(Runs):
    def test_however_the_run_ends(self) -> None:
        for end in ("", "raise AssertionError('red')", "raise KeyboardInterrupt"):
            with self.subTest(end=end):
                self.fresh_base()
                self.finished(self.start(end))
                self.assertEqual(self.left(), [])

    def test_ended_with_a_signal(self) -> None:
        for sent in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(sent=sent):
                self.fresh_base()
                # short sleeps, not a read: a signal that lands just before a blocking call is not seen until the call returns
                # a suite started in the background ignores Ctrl-C, and its children would inherit that
                run = self.start("import time\nwhile True: time.sleep(0.01)", first="import signal; signal.signal(signal.SIGINT, signal.default_int_handler); "
                                 "signal.signal(signal.SIGTERM, signal.SIG_DFL); import test_0hermetic")
                self.ready(run)
                run.send_signal(sent)
                self.assertEqual(self.ends(run), -sent)
                self.assertEqual(self.left(), [])

    def test_a_module_that_only_builds_fixtures(self) -> None:
        self.finished(self.start(first="import fixtures"))
        self.assertEqual(self.left(), [])

    def test_a_program_still_writing(self) -> None:
        writer = ("import tempfile, time\n"
                  "end = time.time() + 0.3\n"
                  "while time.time() < end:\n"
                  "    try: tempfile.mkdtemp()\n"
                  "    except OSError: break\n")
        self.finished(self.start(f"subprocess.Popen([sys.executable, '-c', {writer!r}]); import time; time.sleep(0.1)"))
        time.sleep(0.4)
        self.assertEqual(self.left(), [])

    def test_a_forked_child_that_ends_removes_nothing(self) -> None:
        run = self.start("pid = os.fork()\nif not pid: sys.exit(0)\nos.waitpid(pid, 0); print(os.path.isdir(left))")
        self.assertEqual(run.communicate(timeout=60)[0], "ready\nTrue\n")
        self.assertEqual(self.left(), [])


class KilledRuns(Runs):
    def killed(self) -> str:
        run = self.start("sys.stdin.read()")
        self.ready(run)
        run.kill()
        run.wait(timeout=60)
        (left,) = [n for n in self.left() if n.startswith(f"sdlc-tests-{run.pid}-")]
        return left

    def test_the_next_run_removes_the_folder_of_a_killed_one(self) -> None:
        self.killed()
        self.finished(self.start())
        self.assertEqual(self.left(), [])

    def test_a_living_run_keeps_its_folder(self) -> None:
        living = self.start("sys.stdin.read(); print(os.path.isdir(left))")
        self.ready(living)
        before = self.left()
        self.finished(self.start())
        self.assertEqual(self.left(), before)
        self.assertEqual(living.communicate("", timeout=60)[0], "True\n")
        self.assertEqual(self.left(), [])

    def test_a_process_number_used_again_is_not_the_run(self) -> None:
        for name, owner in ((NAME.format(os.getpid()), "Thu Jan  1 00:00:00 1970"), (NAME.format(1), None)):
            (self.base / name).mkdir()
            if owner:
                (self.base / name / "owner").write_text(owner)
        self.finished(self.start())
        self.assertEqual(self.left(), [NAME.format(1)])  # alive and nothing recorded: kept

    def test_nothing_with_another_name_is_touched(self) -> None:
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        others = ["tmpabcd1234", "sdlc-test-home-abcd1234", NAME.format(gone.pid) + "-kept", f"sdlc-tests-{gone.pid}", "sdlc-tests-x-abcd1234"]
        for name in others:
            (self.base / name).mkdir()
        (self.base / NAME.format(gone.pid)).symlink_to(self.base / others[0])
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / "kept").write_text("x")
        removed = self.base / f"sdlc-tests-{gone.pid}-wxyz5678"
        removed.mkdir()
        (removed / "link").symlink_to(outside)
        self.finished(self.start())
        self.assertEqual(self.left(), sorted([*others, NAME.format(gone.pid)]))
        self.assertEqual((outside / "kept").read_text(), "x")

    def test_a_record_that_cannot_be_read_as_text_keeps_the_folder(self) -> None:
        (self.base / NAME.format(1)).mkdir()
        (self.base / NAME.format(1) / "owner").write_bytes(b"\xff\xfe")
        self.finished(self.start())
        self.assertEqual(self.left(), [NAME.format(1)])


class Refusal(unittest.TestCase):
    """A launch refused for lack of room names the test folders that killed runs left; it removes none of them."""

    def refused(self, leftovers: int) -> tuple[str, list]:
        root, base = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp()).resolve()
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        for number in range(leftovers):
            (base / f"sdlc-tests-{gone.pid}-abcd000{number}").mkdir()
        (base / "tmpabcd1234").mkdir()
        with unittest.mock.patch.object(fleet_disk, "free_bytes", return_value=0), \
                unittest.mock.patch.object(tempfile, "tempdir", str(base)):
            return fleet_disk.refusal(root) or "", os.listdir(base)

    def test_it_names_how_many_there_are(self) -> None:
        message, kept = self.refused(2)
        self.assertIn("2 test folders left by killed runs", message)
        self.assertEqual(len(kept), 3)

    def test_the_status_page_still_reads_the_refusal(self) -> None:
        first = self.refused(2)[0].splitlines()[0]
        self.assertTrue(fleet_status_waits.FLOOR_REFUSAL.fullmatch(first), first)

    def test_a_disk_too_full_to_find_the_temporary_folder_is_still_refused(self) -> None:
        with unittest.mock.patch.object(fleet_disk, "free_bytes", return_value=0), \
                unittest.mock.patch.object(tempfile, "gettempdir", side_effect=FileNotFoundError("No usable temporary directory")):
            self.assertIn("launch refused", fleet_disk.refusal(Path(tempfile.gettempprefix())) or "")

    def test_it_says_nothing_when_there_are_none(self) -> None:
        self.assertNotIn("test folder", self.refused(0)[0])


if __name__ == "__main__":
    unittest.main()
