"""Every check ends, and green says what ran: step time limits, orphan cleanup, the slot line, the green line and its row.
Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import select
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

import check
import state

HERMETIC = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def gone(pid: int, seconds: float = 30) -> bool:
    """True once the process has left the table: a killed child is a zombie until its parent reaps it."""
    until = time.monotonic() + seconds
    while alive(pid) and time.monotonic() < until:
        time.sleep(0.05)
    return not alive(pid)


class Repo(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp()).resolve()
        self.data = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(shutil.rmtree, self.data, True)
        (self.data / "telemetry.on").touch()
        subprocess.run(["git", "init", "-q"], cwd=self.dir, check=True)
        (self.dir / ".sdlc").mkdir()

    def stack(self, **definition) -> None:
        (self.dir / ".sdlc" / "stack.json").write_text(json.dumps(definition))

    def env(self, **more: str) -> dict:
        return {**HERMETIC, "SDLC_DATA_DIR": str(self.data), **more}

    def check(self, **env: str):
        return subprocess.run([sys.executable, str(SCRIPTS / "check.py")], cwd=self.dir, text=True, capture_output=True,
                              check=False, env=self.env(**env), timeout=60)

    def rows(self) -> list[dict]:
        log = self.data / "usage.jsonl"
        rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return [r for r in rows if r["kind"] == "check"]


class StepsEnd(Repo):
    HUNG = "echo 'Found 1 errors.'; sleep 600 & echo $! > .sdlc/child; wait"

    def test_a_step_over_its_limit_is_red_shows_its_output_and_leaves_no_child(self) -> None:
        for limit in (1, {"test": 1}):
            self.stack(check=["test"], commands={"test": self.HUNG}, ratchet={"test": 5}, timeout_s=limit)
            began = time.monotonic()
            out = self.check()
            self.assertLess(time.monotonic() - began, 5, limit)
            self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
            self.assertIn("FAIL test", out.stdout)
            self.assertIn("Found 1 errors.", out.stdout, "what it had written")
            self.assertIn("timed out after 1s (timeout_s)", out.stdout)
            self.assertNotIn("GREEN", out.stdout)
            self.assertTrue(gone(int((self.dir / ".sdlc" / "child").read_text())))

    def test_a_limit_that_is_not_a_positive_number_stops_the_check(self) -> None:
        for value in ("soon", 0, -1, True, None, {"test": "soon"}):
            self.stack(check=["test"], commands={"test": "touch .sdlc/ran"}, timeout_s=value)
            out = self.check()
            self.assertEqual(out.returncode, 2, f"{value}: {out.stdout}{out.stderr}")
            self.assertIn("timeout_s", out.stdout)
            self.assertFalse((self.dir / ".sdlc" / "ran").exists())
            self.assertEqual(self.rows(), [])
            self.assertFalse((self.dir / ".sdlc" / "state.json").exists())


class Fleet(Repo):
    """A repo whose check takes the one slot of a fleet."""

    def setUp(self) -> None:
        super().setUp()
        self.fleet = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.fleet, True)
        (self.fleet / ".sdlc" / "slots").mkdir(parents=True)
        (self.fleet / ".sdlc" / "fleet.json").write_text(json.dumps({"check_slots": 1, "agents": []}))
        self.lock = self.fleet / ".sdlc" / "slots" / "0.lock"

    def in_fleet(self, agent: str = "api") -> dict:
        return {"SDLC_FLEET_ROOT": str(self.fleet), "SDLC_AGENT_NAME": agent}

    def start(self):
        proc = subprocess.Popen([sys.executable, str(SCRIPTS / "check.py")], cwd=self.dir, text=True, stdout=subprocess.PIPE,
                                env=self.env(**self.in_fleet()))
        assert proc.stdout
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc


class Orphans(Fleet):
    def test_the_next_check_ends_what_a_killed_check_left_running(self) -> None:
        self.stack(check=["test"], commands={"test": "sleep 600 & echo $! > .sdlc/child; wait"})
        first, child = self.start(), self.dir / ".sdlc" / "child"
        until = time.monotonic() + 20
        while not (child.exists() and child.read_text().strip() and "pgid" in self.lock.read_text()) and time.monotonic() < until:
            time.sleep(0.05)  # the step can write before check.py has recorded its group
        pid = int(child.read_text())
        self.addCleanup(subprocess.run, ["kill", "-9", str(pid)], capture_output=True)
        first.kill()
        first.wait()
        self.assertTrue(alive(pid), "the step outlives the killed check")
        self.stack(check=["test"], commands={"test": "true"})
        out = self.check(**self.in_fleet("web"))
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("ended process group", out.stdout)
        self.assertTrue(gone(pid))

    def test_a_live_group_that_is_not_the_dead_checks_is_left_alone(self) -> None:
        other = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        dead = subprocess.Popen(["true"])
        dead.wait()
        self.lock.write_text(json.dumps({"agent": "api", "pid": dead.pid, "since": 0, "pgid": other.pid,
                                         "pgid_started": "Thu Jan  1 00:00:00 1970"}))
        self.stack(check=["test"], commands={"test": "true"})
        out = self.check(**self.in_fleet("web"))
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("nothing was ended", out.stdout)
        self.assertIsNone(other.poll())


class Slots(Fleet):
    def held(self):
        """Every slot is busy: this test holds the only one, as another agent's check would."""
        handle = self.lock.open("a")
        self.addCleanup(handle.close)
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.truncate(0)
        handle.write(json.dumps({"agent": "web", "pid": 4242, "since": time.mktime((2026, 12, 24, 14, 3, 0, 0, 0, -1))}))
        handle.flush()
        return handle

    def test_a_check_that_only_lints_does_not_queue(self) -> None:
        self.held()
        self.stack(check=["lint", "format", "test"], commands={"lint": "true", "format": "true", "test": None})
        out = self.check(**self.in_fleet())
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertNotIn("WAIT", out.stdout)

    def test_a_check_with_a_test_or_perf_command_waits_and_names_the_holder(self) -> None:
        for definition in ({"check": ["lint", "test"], "commands": {"lint": "true", "test": "true"}},
                           {"check": ["lint"], "commands": {"lint": "true", "perf": "true"}}):
            holder = self.held()
            self.stack(**definition)
            proc = self.start()
            self.assertTrue(select.select([proc.stdout], [], [], 30)[0], "no WAIT line: fail rather than hang")
            self.assertEqual(proc.stdout.readline(), "WAIT: slot 0 is held by web since 14:03 (pid 4242)\n")
            holder.close()
            self.assertIn("GREEN", proc.communicate(timeout=30)[0])

    def test_the_wait_line_repeats_once_a_minute(self) -> None:
        holder, clock = self.held(), [0.0]

        def sleep(_seconds: float) -> None:
            clock[0] += 25
            if clock[0] >= 125:
                holder.close()

        said = io.StringIO()
        with unittest.mock.patch.object(check.time, "sleep", sleep), \
                unittest.mock.patch.object(check.time, "monotonic", lambda: clock[0]), contextlib.redirect_stdout(said):
            check.acquire_slot(self.lock.parent, 1).close()
        self.assertEqual(said.getvalue().count("WAIT: slot 0"), 2, "at 0s and at 75s; freed at 125s")


class SaysWhatRan(Repo):
    def test_green_names_the_steps_that_ran(self) -> None:
        self.stack(check=["lint", "test", "types"], commands={"lint": "true", "test": "true", "types": None})
        out = self.check()
        self.assertIn("\nGREEN (lint pass, test pass): tree recorded, commit is unblocked\n", out.stdout)

    def test_green_without_a_test_step_says_so(self) -> None:
        self.stack(check=["lint"], commands={"lint": "true"})
        out = self.check()
        self.assertIn("GREEN, NO TEST RAN (lint pass): tree recorded, commit is unblocked. Do not report this as tested.", out.stdout)
        self.assertFalse(self.rows()[0]["tested"])

    def test_the_row_says_what_ran_how_long_and_on_which_commit(self) -> None:
        subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "a"], cwd=self.dir, check=True)
        self.stack(check=["lint", "test-fast"], commands={"lint": "true", "test-fast": "echo 'Found 1 errors.'; exit 1", "perf": "true"},
                   ratchet={"test-fast": 1}, mode="docs-only")
        out = self.check()
        self.assertIn("GREEN (lint pass, test-fast ratchet, perf pass)", out.stdout)
        row = self.rows()[0]
        self.assertEqual((row["tested"], row["green"], row["mode"]), (True, True, "docs-only"))
        self.assertEqual(set(row["seconds"]), {"lint", "test-fast", "perf"})
        self.assertGreaterEqual(row["waited"], 0)
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.dir, capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(row["head"], head)

    def test_a_red_run_leaves_its_row_with_the_step_that_failed(self) -> None:
        for definition, step, verdict in (({"check": ["test"], "commands": {"test": "false"}}, "test", "fail"),
                                          ({"check": ["test"], "commands": {"test": "true", "perf": "false"}}, "perf", "fail"),
                                          ({"check": ["lint"], "commands": {"lint": "x"}, "unavailable": {"lint": "x"}}, "lint", "missing")):
            (self.data / "usage.jsonl").unlink(missing_ok=True)
            self.stack(**definition)
            self.assertEqual(self.check().returncode, 1, definition)
            self.assertEqual([(r["steps"][step], r["green"]) for r in self.rows()], [(verdict, False)], definition)


class WholeOutput(Repo):
    LONG = "seq 100; exit 1"

    def test_a_step_that_is_not_pass_keeps_its_whole_output(self) -> None:
        for name, more, log in (("lint", {}, "lint.log"), ("lint/js", {"ratchet": {"lint/js": 100}, "count": {"lint/js": "(100)"}}, "lint-js.log")):
            self.stack(check=[name], commands={name: self.LONG}, **more)
            out = self.check()
            target = self.dir / ".sdlc" / "check" / log
            self.assertEqual(target.read_text().split(), [str(n) for n in range(1, 101)], out.stdout)
            self.assertIn(f"full output: {target}", out.stdout)

    def test_a_perf_command_that_failed_keeps_it_too(self) -> None:
        self.stack(check=["lint"], commands={"lint": "true", "perf": self.LONG})
        out = self.check()
        self.assertEqual(len((self.dir / ".sdlc" / "check" / "perf.log").read_text().split()), 100, out.stdout)

    def test_the_file_does_not_change_the_tree_record(self) -> None:
        self.stack(check=["lint"], commands={"lint": self.LONG})
        (self.dir / "a.py").write_text("x = 1\n")
        before = state.tree_hash(str(self.dir))
        self.check()
        self.assertTrue((self.dir / ".sdlc" / "check" / "lint.log").exists())
        self.assertEqual(state.tree_hash(str(self.dir)), before)


class EarlyWarning(Repo):
    LINE = "nothing under docs/design/ did"

    def test_source_without_a_design_change_is_warned_first_and_last(self) -> None:
        (self.dir / "a.py").write_text("x = 1\n")
        for command, code in (("true", 0), ("false", 1)):
            self.stack(check=["test"], commands={"test": command})
            out = self.check()
            lines = out.stdout.splitlines()
            self.assertEqual((out.returncode, out.stdout.count(self.LINE)), (code, 2), out.stdout)
            self.assertIn(self.LINE, lines[0])
            self.assertIn(self.LINE, lines[-1])

    def test_no_warning_with_a_design_change_no_source_or_the_gate_off(self) -> None:
        self.stack(check=["test"], commands={"test": "true"})
        self.assertNotIn(self.LINE, self.check().stdout)
        (self.dir / "a.py").write_text("x = 1\n")
        self.assertNotIn(self.LINE, self.check(SDLC_GATES="record=off").stdout)
        (self.dir / "docs" / "design").mkdir(parents=True)
        (self.dir / "docs" / "design" / "a.md").write_text("# a\n")
        self.assertNotIn(self.LINE, self.check().stdout)


TODAY = {"check": ["test", "test39", "typecheck", "types", "lint"], "commands": {"test": "t", "test39": "t39", "typecheck": "c", "types": "y", "lint": "l"},
         "ratchet": {"types": 107, "lint": 326}}


class Land(Repo):
    NO_TEST = "no test step in check or land"

    def define(self, **definition) -> None:
        (self.dir / "sdlc.check.json").write_text(json.dumps(definition))

    def test_without_land_the_fingerprint_is_the_one_before_land_existed(self) -> None:
        self.assertEqual(state.fingerprint(TODAY), "c3ebe78683b91ee77ff66a982faf42e8ca50bb45")
        self.assertNotEqual(state.fingerprint({**TODAY, "land": ["test"]}), "c3ebe78683b91ee77ff66a982faf42e8ca50bb45")
        self.assertNotEqual(state.fingerprint({**TODAY, "land": ["test"]}), state.fingerprint({**TODAY, "land": ["lint"]}))

    def test_a_land_list_of_the_wrong_shape_is_refused(self) -> None:
        for land in ("test", {"test": 1}, [1], ["nope"], ["empty"], None):
            self.define(check=["lint"], commands={"lint": "true", "test": "true", "empty": None}, land=land)
            out = self.check()
            self.assertEqual(out.returncode, 2, f"{land}: {out.stdout}{out.stderr}")
            self.assertIn("malformed sdlc.check.json (land is a list of step names that each have a command)", out.stdout)

    def test_check_ignores_the_land_steps(self) -> None:
        self.define(check=["lint"], commands={"lint": "true", "test-all": "touch .sdlc/ran"}, land=["test-all"])
        out = self.check()
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertFalse((self.dir / ".sdlc" / "ran").exists())
        self.assertNotIn(self.NO_TEST, out.stdout)

    def test_a_tracked_definition_that_never_tests_is_warned_about(self) -> None:
        for more, warned in (({}, True), ({"land": ["lint"]}, True), ({"land": ["test"]}, False)):
            self.define(check=["lint"], commands={"lint": "true", "test": "true"}, **more)
            self.assertEqual(f"WARNING: sdlc.check.json: {self.NO_TEST}" in self.check().stdout, warned, more)
        (self.dir / "sdlc.check.json").unlink()
        self.stack(check=["lint"], commands={"lint": "true"})
        self.assertNotIn(self.NO_TEST, self.check().stdout, "only a tracked definition is named")


class ReviewFindings(Fleet):
    def test_a_hangup_ends_the_running_step_too(self) -> None:
        self.stack(check=["test"], commands={"test": "sleep 600 & echo $! > .sdlc/child; wait"})
        proc, child = self.start(), self.dir / ".sdlc" / "child"
        until = time.monotonic() + 20
        while not (child.exists() and child.read_text().strip()) and time.monotonic() < until:
            time.sleep(0.05)
        pid = int(child.read_text())
        proc.send_signal(signal.SIGHUP)
        proc.wait(timeout=20)
        self.assertTrue(gone(pid))

    def signalled_in_popen(self, number: int, *, then_fail: bool) -> tuple[object, list[int]]:
        """(the exit code, the step's pid) of a bounded step whose signal lands before Popen has returned."""
        self.addCleanup(signal.signal, signal.SIGHUP, signal.signal(signal.SIGHUP, signal.SIG_DFL))  # caught even under nohup
        started: list[int] = []

        class Signalled(subprocess.Popen):
            def __init__(self, *args, **kwargs) -> None:
                if not then_fail:
                    super().__init__(*args, **kwargs)
                    started.append(self.pid)
                os.kill(os.getpid(), number)
                if then_fail:
                    raise OSError("no such step")

        with unittest.mock.patch.object(check.perf.subprocess, "Popen", Signalled), self.assertRaises(SystemExit) as stopped:
            check.perf.bounded("sleep 600", self.dir, 20)
        return stopped.exception.code, started

    def test_a_signal_that_lands_inside_popen_still_ends_the_step(self) -> None:
        for number in (signal.SIGTERM, signal.SIGHUP):
            code, started = self.signalled_in_popen(number, then_fail=False)
            self.addCleanup(lambda pid=started[0]: alive(pid) and os.kill(pid, signal.SIGKILL))
            self.assertEqual((code, gone(started[0], 5)), (128 + number, True), number)

    def test_a_signal_still_ends_the_check_when_popen_fails(self) -> None:
        for number in (signal.SIGTERM, signal.SIGHUP):
            self.assertEqual(self.signalled_in_popen(number, then_fail=True)[0], 128 + number)

    def test_a_check_interrupted_in_the_perf_step_is_not_logged_green(self) -> None:
        def stop(*_args, **_kwargs):
            raise KeyboardInterrupt

        stack = {"check": ["lint"], "commands": {"lint": "true"}}
        with unittest.mock.patch.object(check.perf, "gate", stop), unittest.mock.patch.object(check.events, "check") as row, \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(KeyboardInterrupt):
            check.run_checks(stack, self.dir, {})
        self.assertFalse(row.call_args[0][1]["green"])

    def test_without_ps_a_start_time_is_unknown_and_the_check_goes_on(self) -> None:
        with unittest.mock.patch.dict(os.environ, {"PATH": str(self.data)}):
            self.assertEqual(check.started_at(os.getpid()), "")

    def test_no_group_is_ended_unless_every_guard_passes(self) -> None:
        dead = subprocess.Popen(["true"])
        dead.wait()
        good = {"pid": dead.pid, "pgid": 4242, "pgid_started": "then"}
        for holder, killed in ((good, 1), ({**good, "pid": os.getpid()}, 0), ({**good, "pgid": os.getpgrp()}, 0), ({**good, "pgid": 1}, 0),
                               ({**good, "pgid": "4242"}, 0), ({**good, "pid": None}, 0), ({**good, "pgid_started": ""}, 0), ({}, 0)):
            sent: list = []
            with unittest.mock.patch.object(check.os, "killpg", lambda pgid, number, seen=sent: seen.append(number)), \
                    unittest.mock.patch.object(check, "started_at", lambda pid: "then"), contextlib.redirect_stdout(io.StringIO()):
                check.end_orphan(holder)
            self.assertEqual(sent.count(signal.SIGKILL), killed, holder)

    def test_a_step_name_that_is_not_text_is_a_malformed_definition(self) -> None:
        self.stack(check=[1], commands={})
        out = self.check()
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)

    def test_no_record_warning_when_the_commit_gate_is_off(self) -> None:
        (self.dir / "a.py").write_text("x = 1\n")
        self.stack(check=["test"], commands={"test": "true"})
        self.assertNotIn("nothing under docs/design/", self.check(SDLC_GATES="commit=off").stdout)


if __name__ == "__main__":
    unittest.main()
