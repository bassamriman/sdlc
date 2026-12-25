"""A green check speaks for the exact code it ran on, the record of it survives several writers, and every check ends
and can be waited for. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fixtures
import guard
import scan
import state

HERMETIC = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}
ME = ("-c", "user.email=a@b", "-c", "user.name=a")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *ME, *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def committed(folder: Path) -> None:
    git(folder, "init", "-q", "-b", "main")
    (folder / ".gitignore").write_text("*.cache\n")
    (folder / "a.txt").write_text("one\n")
    git(folder, "add", ".")
    git(folder, "commit", "-q", "-m", "one")
    (folder / ".sdlc").mkdir()
    state.exclude_from_git(folder)


def until(done, seconds: float = 20) -> None:
    end = time.monotonic() + seconds
    while not done():
        if time.monotonic() > end:
            raise AssertionError("nothing happened in time")
        time.sleep(0.02)


class Repo(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp()).resolve()
        self.data = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(shutil.rmtree, self.data, True)
        fixtures.copy_of("exact-green", committed, self.dir)

    def stack(self, command: str = "true", **more) -> None:
        (self.dir / ".sdlc" / "stack.json").write_text(json.dumps({"check": ["test"], "commands": {"test": command}, **more}))

    def env(self) -> dict:
        return {**HERMETIC, "SDLC_DATA_DIR": str(self.data)}

    def start(self, *args: str):
        proc = subprocess.Popen([sys.executable, str(SCRIPTS / "check.py"), *args], cwd=self.dir, text=True, env=self.env(),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(proc.communicate)
        self.addCleanup(proc.kill)
        return proc

    def check(self, *args: str):
        return subprocess.run([sys.executable, str(SCRIPTS / "check.py"), *args], cwd=self.dir, text=True, capture_output=True,
                              check=False, env=self.env(), timeout=60)

    def green(self) -> bool:
        """What the commit gate answers."""
        return guard.gate_open(str(self.dir))


class EditedWhileItRan(Repo):
    HELD = "touch .sdlc/started; while [ ! -f .sdlc/go ]; do sleep 0.05; done"

    def test_a_step_that_rewrites_a_tracked_file_is_not_green_and_names_it(self) -> None:
        self.stack("echo two > a.txt")
        out = self.check()
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertNotIn("\nGREEN", out.stdout)
        self.assertIn("the tree changed while the check ran", out.stdout)
        self.assertIn("tracked: a.txt", out.stdout)
        self.assertNotIn("checked_hash", state.load(str(self.dir)))
        again = self.check()
        self.assertEqual(again.returncode, 0, "the second run writes the same bytes: " + again.stdout)
        self.assertTrue(self.green())

    def test_an_edit_from_outside_while_a_step_waits_is_not_green(self) -> None:
        self.stack(self.HELD, timeout_s=30)
        running = self.start()
        until((self.dir / ".sdlc" / "started").exists)
        (self.dir / "late.py").write_text("x = 1\n")
        (self.dir / ".sdlc" / "go").touch()
        out = running.communicate(timeout=30)[0]
        self.assertEqual(running.returncode, 1, out)
        self.assertIn("late.py", out)
        self.assertNotIn("checked_hash", state.load(str(self.dir)))

    def test_at_most_ten_names_are_said(self) -> None:
        self.stack("for i in 01 02 03 04 05 06 07 08 09 10 11 12; do touch new$i; done")
        out = self.check()
        self.assertIn("new10", out.stdout)
        self.assertNotIn("new11", out.stdout)
        self.assertIn("and 2 more", out.stdout)

    def test_an_ignored_file_a_step_writes_changes_nothing(self) -> None:
        self.stack("touch build.cache")
        out = self.check()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertTrue(self.green())

    def test_a_definition_that_changes_during_the_run_is_not_green(self) -> None:
        self.stack("""printf '{"check": ["test"], "commands": {"test": "true"}}' > .sdlc/stack.json""")
        out = self.check()
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("check definition changed", out.stdout)

    def test_a_base_that_moves_during_the_run_is_not_green(self) -> None:
        git(self.dir, "branch", "base")
        (self.dir / ".sdlc" / "state.json").write_text(json.dumps({"base_ref": "base"}))
        self.stack("git -c user.email=a@b -c user.name=a commit-tree -p base -m two 'base^{tree}' | xargs git update-ref refs/heads/base")
        out = self.check()
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("base moved", out.stdout)


class OnlyThisContent(Repo):
    def setUp(self) -> None:
        super().setUp()
        self.stack()

    def assert_green_check(self) -> None:
        out = self.check()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertTrue(self.green())

    def commit(self, name: str, text: str) -> None:
        (self.dir / name).write_text(text)
        git(self.dir, "add", name)
        git(self.dir, "commit", "-q", "-m", name)

    def test_a_clean_record_does_not_count_on_another_commit(self) -> None:
        git(self.dir, "branch", "old")
        self.commit("b.txt", "b\n")
        self.assert_green_check()
        git(self.dir, "switch", "-q", "old")
        self.assertFalse(self.green(), "switch")
        git(self.dir, "switch", "-q", "main")
        self.assertTrue(self.green(), "back on the checked content")
        git(self.dir, "reset", "-q", "--hard", "HEAD~1")
        self.assertFalse(self.green(), "reset")
        git(self.dir, "switch", "-q", "-c", "side")
        self.commit("c.txt", "c\n")
        self.assert_green_check()
        git(self.dir, "merge", "-q", "--no-edit", "main@{1}")
        self.assertFalse(self.green(), "merge")

    def test_check_then_stage_then_commit_stays_green(self) -> None:
        (self.dir / "a.txt").write_text("two\n")
        (self.dir / "new.txt").write_text("new\n")
        self.assert_green_check()
        git(self.dir, "add", "-A")
        self.assertTrue(self.green(), "staging is not a change")
        git(self.dir, "commit", "-q", "-m", "two")
        self.assert_green_check()
        git(self.dir, "commit", "-q", "--amend", "-m", "reworded")
        self.assertTrue(self.green(), "the same content under another commit")

    def test_a_rename_is_not_the_same_tree_as_a_copy(self) -> None:
        shutil.copy(self.dir / "a.txt", self.dir / "b.txt")
        self.assert_green_check()
        (self.dir / "b.txt").unlink()
        git(self.dir, "mv", "a.txt", "b.txt")
        self.assertFalse(self.green())

    def test_the_exec_bit_and_a_link_target_count(self) -> None:
        (self.dir / "x").write_text("same\n")
        (self.dir / "y").write_text("same\n")
        os.symlink("x", self.dir / "link")
        self.assert_green_check()
        (self.dir / "link").unlink()
        os.symlink("y", self.dir / "link")
        self.assertFalse(self.green(), "link")
        self.assert_green_check()
        (self.dir / "x").chmod(0o755)
        self.assertFalse(self.green(), "mode")


class TheTreeACommitWouldGive(Repo):
    """"HEAD's tree is the tested tree" must hold after a commit of everything, and after no other commit."""

    def setUp(self) -> None:
        super().setUp()
        self.stack()
        sub = self.dir / "sub"
        sub.mkdir()
        git(sub, "init", "-q")
        git(sub, "commit", "-q", "--allow-empty", "-m", "s")
        git(self.dir, "add", "sub")
        git(self.dir, "commit", "-q", "-m", "sub")

    def recorded(self) -> str | None:
        out = self.check()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        return state.load(str(self.dir)).get("checked_commit_tree")

    def head_tree(self) -> str:
        return git(self.dir, "rev-parse", "HEAD^{tree}")

    def objects(self) -> str:
        return git(self.dir, "count-objects", "-v")

    def test_a_commit_of_everything_gives_it_and_the_repository_is_not_touched(self) -> None:
        (self.dir / "a.txt").write_text("two\n")
        (self.dir / "new.txt").write_text("new\n")
        (self.dir / "build.cache").write_text("ignored\n")
        before = self.objects(), git(self.dir, "status", "--porcelain")
        tree = self.recorded()
        self.assertEqual((self.objects(), git(self.dir, "status", "--porcelain")), before)
        git(self.dir, "add", "-A")
        git(self.dir, "commit", "-q", "-m", "all")
        self.assertEqual(self.head_tree(), tree)

    def test_a_partial_commit_does_not_give_it(self) -> None:
        (self.dir / "a.txt").write_text("two\n")
        (self.dir / "new.txt").write_text("new\n")
        tree = self.recorded()
        git(self.dir, "add", "a.txt")
        git(self.dir, "commit", "-q", "-m", "part")
        self.assertNotEqual(self.head_tree(), tree)

    def test_a_mode_change_left_out_does_not_give_it(self) -> None:
        (self.dir / "a.txt").chmod(0o755)
        (self.dir / "new.txt").write_text("new\n")
        tree = self.recorded()
        git(self.dir, "add", "new.txt")
        git(self.dir, "commit", "-q", "-m", "part")
        self.assertNotEqual(self.head_tree(), tree)
        git(self.dir, "commit", "-q", "-am", "mode")
        self.assertEqual(self.head_tree(), tree)

    def test_a_submodule_counts_by_its_commit_and_a_dirty_one_records_no_tree(self) -> None:
        git(self.dir / "sub", "commit", "-q", "--allow-empty", "-m", "s2")
        tree = self.recorded()
        self.assertNotEqual(self.head_tree(), tree, "the new submodule commit is not committed yet")
        git(self.dir, "commit", "-q", "-am", "bump")
        self.assertEqual(self.head_tree(), tree)
        (self.dir / "sub" / "loose").write_text("tested, and no commit here can hold it\n")
        self.assertIsNone(self.recorded())
        self.assertTrue(self.green())


class TheRecordHasSeveralWriters(Repo):
    WRITER = ("import sys; sys.path.insert(0, sys.argv[1]); import state\n"
              "for i in range(30): assert state.main(['state.py', 'set', f'{sys.argv[2]}-{i}', 'v']) == 0")

    def record(self) -> Path:
        return self.dir / ".sdlc" / "state.json"

    def held(self) -> None:
        """Another writer has the record and does not let go."""
        handle = (self.dir / ".sdlc" / "state.lock").open("a")
        self.addCleanup(handle.close)
        fcntl.flock(handle, fcntl.LOCK_EX)
        self.record().write_text('{"kept": "yes"}')

    def run_script(self, name: str, *args: str, stdin: str = ""):
        return subprocess.run([sys.executable, str(SCRIPTS / name), *args], cwd=self.dir, input=stdin, text=True,
                              capture_output=True, check=False, env=self.env(), timeout=60)

    def test_writers_lose_no_key_and_a_reader_never_sees_half_a_file(self) -> None:
        self.record().write_text(json.dumps({"pad": "x" * 200_000}))  # large enough that a plain write is seen half done
        writers = [subprocess.Popen([sys.executable, "-c", self.WRITER, str(SCRIPTS), f"w{n}"], cwd=self.dir, env=self.env()) for n in range(5)]
        for writer in writers:
            self.addCleanup(writer.wait)
            self.addCleanup(writer.kill)
        broken = 0
        while any(writer.poll() is None for writer in writers):
            try:
                json.loads(self.record().read_text())
            except ValueError:
                broken += 1
        self.assertEqual([writer.returncode for writer in writers], [0] * 5)
        self.assertEqual(broken, 0)
        self.assertEqual(len(json.loads(self.record().read_text())), 1 + 5 * 30)

    def test_a_writer_that_cannot_get_the_lock_says_so_and_records_nothing(self) -> None:
        self.held()
        out = self.run_script("state.py", "set", "a", "b")
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("lock", out.stderr)
        self.stack()
        checked = self.check()
        self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
        self.assertIn("nothing was recorded", checked.stdout)
        self.assertNotIn("\nGREEN", checked.stdout)
        said = self.run_script("reviewrec.py", stdin=json.dumps({"agent_type": "reviewer", "cwd": str(self.dir)}))
        self.assertIn("review was not recorded", said.stderr)
        self.assertEqual(self.record().read_text(), '{"kept": "yes"}')

    def test_the_pr_hook_does_not_say_recorded_when_nothing_was(self) -> None:
        self.held()
        event = {"tool_input": {"command": "gh pr create --fill"}, "tool_response": {"stdout": "https://github.com/o/r/pull/7\n"}}
        out = self.run_script("prlink.py", stdin=json.dumps(event))
        self.assertNotIn("recorded PR", out.stdout)
        self.assertIn("not recorded", out.stdout)

    def test_a_file_that_cannot_be_read_is_not_replaced(self) -> None:
        for text in ("{half", "[1]", ""):
            self.record().write_text(text)
            out = self.run_script("state.py", "set", "a", "b")
            self.assertEqual((out.returncode, self.record().read_text()), (1, text), out.stderr)
            with self.assertRaises(state.RecordError):
                state.save({"a": "b"}, str(self.dir))

    def test_the_slice_warning_keeps_a_key_written_after_it_read(self) -> None:
        self.record().write_text('{"other": 1}')
        with unittest.mock.patch.object(scan.st, "load", lambda *_: {}):
            self.assertTrue(scan.slice_warn_due(self.dir, 500))
        self.assertEqual(json.loads(self.record().read_text())["other"], 1)


if __name__ == "__main__":
    unittest.main()
