"""A green check speaks for the exact code it ran on, the record of it survives several writers, and every check ends
and can be waited for. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import fcntl
import io
import json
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

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import check
import fixtures
import guard
import perf
import scan
import state

HERMETIC = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}
ME = ("-c", "user.email=a@b", "-c", "user.name=a")


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def gone(pid: int, seconds: float = 20) -> bool:
    end = time.monotonic() + seconds
    while alive(pid) and time.monotonic() < end:
        time.sleep(0.02)
    return not alive(pid)


def patched_target(name: str) -> tuple:
    return (perf.subprocess, name) if name == "Popen" else (perf.os, name)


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


def until(done, seconds: float = 90) -> None:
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
    HELD = "touch .sdlc/started; while [ -d .sdlc ] && [ ! -f .sdlc/go ]; do sleep 0.05; done"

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

    def test_a_base_that_moves_during_the_run_stays_green_on_the_base_it_started_with(self) -> None:
        git(self.dir, "branch", "base")
        started_on = git(self.dir, "rev-parse", "base")
        (self.dir / ".sdlc" / "state.json").write_text(json.dumps({"base_ref": "base"}))
        self.stack("git -c user.email=a@b -c user.name=a commit-tree -p base -m two 'base^{tree}' | xargs git update-ref refs/heads/base")
        out = self.check()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("base moved", out.stdout)
        self.assertEqual(state.load(str(self.dir))["checked_base"], started_on)

    def test_a_new_file_a_step_writes_is_red_and_says_what_to_do(self) -> None:
        self.stack("date > report.txt")
        out = self.check()
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        for said in ("report.txt", ".gitignore", "commit it", "from outside"):
            self.assertIn(said, out.stdout)


class ARedRunTakesTheGreenAway(Repo):
    """The gate agrees with the last answer about the tree: only a step that failed says anything new."""

    def green_then(self, command: str, **more):
        """A green record of this tree, then a second run whose step does `command` while .sdlc/second exists."""
        self.stack(f"if [ -f .sdlc/second ]; then {command}; fi", **more)
        self.assertEqual(self.check().returncode, 0)
        self.assertTrue(self.green())
        (self.dir / ".sdlc" / "second").touch()

    def test_a_step_that_fails_on_the_recorded_tree_closes_the_gate(self) -> None:
        self.green_then("exit 1")
        self.assertEqual(self.check().returncode, 1)
        self.assertFalse(self.green())
        self.assertNotIn("checked_commit_tree", state.load(str(self.dir)))

    def test_it_does_so_after_the_commit_of_that_tree_too(self) -> None:
        (self.dir / "a.txt").write_text("two\n")
        self.green_then("exit 1")
        git(self.dir, "commit", "-q", "-am", "two")
        self.assertEqual(self.check().returncode, 1)
        self.assertNotIn("checked_commit_tree", state.load(str(self.dir)))
        self.assertEqual(self.check("--wait").returncode, 1)

    def test_a_step_that_fails_on_another_tree_leaves_it(self) -> None:
        self.green_then("exit 1")
        (self.dir / "a.txt").write_text("two\n")
        self.assertEqual(self.check().returncode, 1)
        (self.dir / "a.txt").write_text("one\n")
        self.assertTrue(self.green())

    def test_a_step_that_could_not_start_leaves_it(self) -> None:
        self.green_then("no-such-tool-xyz")
        self.assertIn("MISSING test", self.check().stdout)
        self.assertTrue(self.green())

    def test_a_perf_command_that_could_not_start_leaves_it(self) -> None:
        self.stack()
        self.assertEqual(self.check().returncode, 0)
        with contextlib.redirect_stdout(io.StringIO()), unittest.mock.patch.object(perf.frontend, "changed", lambda *_: None):
            ran: dict = {}
            self.assertFalse(perf.gate({"commands": {"perf": "no-such-tool-xyz"}}, self.dir, ran=ran))
        self.assertEqual(ran["perf"], "missing")

    def test_it_goes_after_a_commit_of_only_a_part(self) -> None:
        (self.dir / "a.txt").write_text("two\n")
        (self.dir / "b.txt").write_text("b\n")
        self.green_then("exit 1")
        git(self.dir, "commit", "-q", "-am", "part")
        self.assertEqual(self.check().returncode, 1)
        self.assertNotIn("checked_commit_tree", state.load(str(self.dir)))

    def test_a_deleted_path_is_not_told_to_be_ignored(self) -> None:
        self.stack("git rm -q a.txt")
        self.assertNotIn(".gitignore", self.check().stdout)

    def test_an_interrupted_run_leaves_it(self) -> None:
        self.green_then("touch .sdlc/started; sleep 600", timeout_s=60)
        running = self.start()
        until((self.dir / ".sdlc" / "started").exists)
        running.send_signal(signal.SIGTERM)
        running.communicate(timeout=30)
        self.assertTrue(self.green())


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
    WRITER = ("import sys; sys.path.insert(0, sys.argv[1]); import state; state.LOCK_WAIT_S = 60\n"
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


class WaitingForACheck(Repo):
    HELD = "touch .sdlc/started; while [ -d .sdlc ] && [ ! -f .sdlc/go ]; do sleep 0.05; done"

    def running(self, command: str):
        self.stack(f"{self.HELD}; {command}", timeout_s=30)
        check_run = self.start()
        until((self.dir / ".sdlc" / "started").exists)
        waiter = self.start("--wait")
        self.assertIn("WAIT", waiter.stdout.readline())
        return check_run, waiter

    def test_it_prints_the_result_lines_and_exits_with_the_verdict(self) -> None:
        for command, code, line in (("true", 0, "GREEN (test pass)"), ("false", 1, "FAIL test")):
            (self.dir / ".sdlc" / "started").unlink(missing_ok=True)
            (self.dir / ".sdlc" / "go").unlink(missing_ok=True)
            check_run, waiter = self.running(command)
            (self.dir / ".sdlc" / "go").touch()
            out = waiter.communicate(timeout=30)[0]
            self.assertEqual((waiter.returncode, check_run.wait(timeout=30)), (code, code), out)
            self.assertIn(line, out)
            again = self.check("--wait")
            self.assertEqual(again.returncode, code, "the same tree, asked later: " + again.stdout)
            self.assertIn(line, again.stdout)

    def test_a_check_that_died_has_no_verdict(self) -> None:
        check_run, waiter = self.running("true")
        check_run.kill()
        self.addCleanup((self.dir / ".sdlc" / "go").touch)  # the step it left behind ends itself
        out = waiter.communicate(timeout=30)[0]
        self.assertEqual(waiter.returncode, 2, out)
        self.assertIn("without a result", out)

    def test_nothing_running_and_nothing_recorded_for_this_tree_is_2(self) -> None:
        self.stack()
        self.assertEqual(self.check("--wait").returncode, 2)
        self.assertEqual(self.check().returncode, 0)
        (self.dir / "a.txt").write_text("two\n")
        self.assertEqual(self.check("--wait").returncode, 2)

    def test_a_check_still_counts_after_the_commit_of_everything(self) -> None:
        self.stack()
        (self.dir / "a.txt").write_text("two\n")
        self.assertEqual(self.check().returncode, 0)
        git(self.dir, "commit", "-q", "-am", "two")
        out = self.check("--wait")
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)


class StepsEndWithTheCheck(Repo):
    def bounded_with(self, patched: str, fake, raised) -> None:
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            self.addCleanup(signal.signal, number, signal.signal(number, signal.getsignal(number)))
        signal.signal(signal.SIGINT, signal.default_int_handler)  # a background job ignores it
        with unittest.mock.patch.object(*patched_target(patched), fake), self.assertRaises(raised):
            perf.bounded("sleep 600", self.dir, 20)

    def test_an_interrupt_while_the_process_starts_leaves_no_step(self) -> None:
        started: list[int] = []

        class Interrupted(subprocess.Popen):
            def __init__(self, *args, **kwargs) -> None:
                super().__init__(*args, **kwargs)
                started.append(self.pid)
                if len(started) == 1:
                    os.kill(os.getpid(), signal.SIGINT)

        self.bounded_with("Popen", Interrupted, KeyboardInterrupt)
        self.addCleanup(lambda: alive(started[0]) and os.kill(started[0], signal.SIGKILL))
        self.assertTrue(gone(started[0]))

    def test_a_second_signal_during_the_kill_does_not_stop_it(self) -> None:
        real, groups = os.killpg, []

        def signalled(group: int, number: int) -> None:
            groups.append(group)
            os.kill(os.getpid(), signal.SIGTERM)
            real(group, number)

        class Started(subprocess.Popen):
            def wait(self, timeout=None):
                if timeout == 20:
                    os.kill(os.getpid(), signal.SIGINT)
                return super().wait(timeout)

        with unittest.mock.patch.object(perf.subprocess, "Popen", Started):
            self.bounded_with("killpg", signalled, (KeyboardInterrupt, SystemExit))
        self.addCleanup(lambda: alive(groups[0]) and real(groups[0], signal.SIGKILL))
        self.assertTrue(gone(groups[0]))

    def test_a_child_in_its_own_session_ends_with_the_limit(self) -> None:
        program = ("import pathlib, subprocess; child = subprocess.Popen(['sleep', '600'], start_new_session=True); "
                   "pathlib.Path('child').write_text(str(child.pid)); child.wait()")
        child = self.dir / "child"

        class OverItsLimit(subprocess.Popen):
            def wait(self, timeout=None):
                if timeout == 600:  # the step: over its limit once its child is there, however slow the machine
                    until(lambda: child.exists() and child.read_text())
                    raise subprocess.TimeoutExpired("step", timeout)
                return super().wait(timeout)

        with unittest.mock.patch.object(perf.subprocess, "Popen", OverItsLimit):
            out, why = perf.bounded(f'{sys.executable} -c "{program}"', self.dir, 600)
        self.assertIsNone(out, why)
        pid = int((self.dir / "child").read_text())
        self.addCleanup(lambda: alive(pid) and os.kill(pid, signal.SIGKILL))
        self.assertTrue(gone(pid))


class BoundedOutput(Repo):
    BIG = ("echo FIRST-LINE; head -c 3000000 /dev/zero | tr '\\0' 'a'; echo; echo 'ImportError: Failed to import test module: x'; "
           "head -c 3000000 /dev/zero | tr '\\0' 'b'; echo; echo LAST-LINE; echo 'Found 1 errors.'; exit 1")

    def test_the_first_and_last_part_are_kept_and_the_cut_is_said(self) -> None:
        out, _ = perf.bounded(f"({self.BIG}) ; true", self.dir, 30)
        noisy, _ = perf.bounded("head -c 3000000 /dev/zero; head -c 3000000 /dev/zero >&2", self.dir, 30)
        assert out and noisy
        self.assertLessEqual(len(out.stdout) + len(out.stderr), 2_000_000)
        self.assertLessEqual(len(noisy.stdout) + len(noisy.stderr), 2_000_000)
        for part in ("FIRST-LINE", "LAST-LINE", "bytes cut"):
            self.assertIn(part, out.stdout)

    def test_tests_that_never_loaded_are_seen_in_the_part_that_was_cut(self) -> None:
        verdict, _, count = check.measure(self.BIG, self.dir)
        self.assertEqual((verdict, count), ("fail", None), "so no ratchet can pass it")

    def test_a_time_limit_for_no_step_is_an_error(self) -> None:
        self.stack(timeout_s={"test": 5, "tets": 5})
        out = self.check()
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertIn("tets", out.stdout)


class ReviewFindings(Repo):
    def test_a_tree_git_cannot_read_is_never_green(self) -> None:
        self.stack()
        self.assertEqual(self.check().returncode, 0)
        (self.dir / ".git" / "index").write_bytes(b"not an index")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(self.green())
        out = self.check()
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("git could not read the tree", out.stdout)
        self.assertNotIn("\nGREEN", out.stdout)

    def test_wait_is_not_green_when_git_cannot_say_what_changed(self) -> None:
        self.stack()
        self.assertEqual(self.check().returncode, 0)
        (self.dir / "a.txt").write_text("untested\n")
        (self.dir / ".git" / "index").write_bytes(b"not an index")
        out = self.check("--wait")
        self.assertEqual(out.returncode, 2, out.stdout)

    def test_a_line_that_lies_across_the_cut_is_still_seen(self) -> None:
        kept_head = 100_000 // 2 - 2600  # what clipped keeps of the start under this limit, with one pattern
        with tempfile.TemporaryFile() as out:
            out.write(b"a" * (kept_head - 11) + b"\nImportError: Failed to import test module: x\n" + b"b\n" * 100_000)
            text = perf.clipped(out, out.tell(), 100_000, [check.NOT_RUN])
        self.assertRegex(text, check.NOT_RUN)

    def test_a_perf_report_that_was_cut_is_not_judged(self) -> None:
        noise = "head -c 1500000 /dev/zero | tr '\\0' 'n'; echo"
        rows = f"""echo '{{"route": "/", "lcp_ms": 1000}}'; {noise}; echo '{{"route": "/slow", "lcp_ms": 9000}}'; {noise}; echo '{{"route": "/b", "lcp_ms": 1100}}'"""
        said = io.StringIO()
        with contextlib.redirect_stdout(said), unittest.mock.patch.object(perf.frontend, "changed", lambda *_: None):
            passed = perf.gate({"commands": {"perf": rows}, "budgets": {"lcp_ms": 2500}}, self.dir)
        self.assertFalse(passed, said.getvalue())
        self.assertIn("cut", said.getvalue())

    def test_later_matching_lines_do_not_push_out_tests_that_never_loaded(self) -> None:
        filler = "head -c 1200000 /dev/zero | tr '\\0' 'a'; echo"
        command = (f"{filler}; echo 'ImportError: Failed to import test module: x'; "
                   "for i in $(seq 40); do echo 'request failed in 0.3s'; done; "
                   f"{filler}; echo 'Found 1 errors.'; exit 1")
        self.assertIsNone(check.measure(command, self.dir)[2])

    def test_an_unreadable_record_does_not_cost_the_scan_its_findings(self) -> None:
        (self.dir / ".sdlc" / "state.json").write_text("{half")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertTrue(scan.slice_warn_due(self.dir, 500))

    def test_a_red_run_after_a_green_one_of_the_same_tree_is_what_wait_answers(self) -> None:
        self.stack("test ! -f .sdlc/broken")
        self.assertEqual(self.check().returncode, 0)
        (self.dir / ".sdlc" / "broken").touch()
        self.assertEqual(self.check().returncode, 1)
        out = self.check("--wait")
        self.assertEqual(out.returncode, 1, out.stdout)

    def test_a_path_git_is_told_to_overlook_records_no_commit_tree(self) -> None:
        self.stack()
        for flag in ("--skip-worktree", "--assume-unchanged"):
            git(self.dir, "update-index", flag, "a.txt")
            (self.dir / "a.txt").write_text("local\n")
            self.assertIsNone(state.commit_tree(str(self.dir)), flag)
            git(self.dir, "update-index", flag.replace("--", "--no-"), "a.txt")


if __name__ == "__main__":
    unittest.main()
