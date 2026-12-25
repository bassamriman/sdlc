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
from pathlib import Path

# isort: off
import test_0hermetic  # noqa: F401  (a lone run of this module gets the scratch HOME)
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
        self.assertEqual(run.stdout.readline(), "ready\n", "the run did not start")

    def left(self) -> list:
        return sorted(os.listdir(self.base))


class NothingLeft(Runs):
    def test_however_the_run_ends(self) -> None:
        for end in ("", "raise AssertionError('red')", "raise KeyboardInterrupt"):
            with self.subTest(end=end):
                self.start(end).communicate(timeout=60)
                self.assertEqual(self.left(), [])

    def test_ended_with_a_signal(self) -> None:
        for sent in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(sent=sent):
                run = self.start("sys.stdin.read()")
                self.ready(run)
                run.send_signal(sent)
                run.wait(timeout=60)
                self.assertEqual(run.returncode, -sent)
                self.assertEqual(self.left(), [])

    def test_a_module_that_only_builds_fixtures(self) -> None:
        self.start(first="import fixtures").communicate(timeout=60)
        self.assertEqual(self.left(), [])

    def test_a_program_still_writing(self) -> None:
        writer = ("import tempfile, time\n"
                  "end = time.time() + 0.3\n"
                  "while time.time() < end:\n"
                  "    try: tempfile.mkdtemp()\n"
                  "    except OSError: break\n")
        self.start(f"subprocess.Popen([sys.executable, '-c', {writer!r}]); import time; time.sleep(0.1)").communicate(timeout=60)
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
        self.start().communicate(timeout=60)
        self.assertEqual(self.left(), [])

    def test_a_living_run_keeps_its_folder(self) -> None:
        living = self.start("sys.stdin.read(); print(os.path.isdir(left))")
        self.ready(living)
        before = self.left()
        self.start().communicate(timeout=60)
        self.assertEqual(self.left(), before)
        self.assertEqual(living.communicate("", timeout=60)[0], "True\n")
        self.assertEqual(self.left(), [])

    def test_a_process_number_used_again_is_not_the_run(self) -> None:
        for name, owner in ((NAME.format(os.getpid()), "Thu Jan  1 00:00:00 1970"), (NAME.format(1), None)):
            (self.base / name).mkdir()
            if owner:
                (self.base / name / "owner").write_text(owner)
        self.start().communicate(timeout=60)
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
        self.start().communicate(timeout=60)
        self.assertEqual(self.left(), sorted([*others, NAME.format(gone.pid)]))
        self.assertEqual((outside / "kept").read_text(), "x")


if __name__ == "__main__":
    unittest.main()
