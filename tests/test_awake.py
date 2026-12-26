"""Nothing in a fleet sleeps or dies unnoticed, and the owner is told only what is true. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import bus
import fleet_delivery
import fleet_sessions
import fleet_wakes
import test_0hermetic  # noqa: F401  (a lone run of this module must not reach the real claude CLI)
from test_fleet_slices import clone_dir, fleet, fleetpatch, make_root

SID = "cccccccc-1111-2222-3333-444444444444"


def setUpModule() -> None:
    """Rows written by wakes go to a scratch folder, never the developer's log."""
    scratch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()})
    scratch.start()
    unittest.addModuleCleanup(scratch.stop)


def row(status: str = "busy", **extra) -> dict:
    return {"sessionId": SID, "id": SID[:8], "name": "sdlc/epic/api", "status": status, **extra}


def clone_of(root: Path) -> Path:
    clone_dir(root, "api")
    return fleet.repo_dir(root, fleet.load_fleet(root)["agents"][0])


def holding(path: Path) -> subprocess.Popen:
    """Another process that holds the lock as a running check does, until killed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    script = ("import fcntl,sys,time\nf=open(sys.argv[1],'a')\nfcntl.flock(f,fcntl.LOCK_SH)\n"
              "print('held',flush=True)\ntime.sleep(60)")
    process = subprocess.Popen([sys.executable, "-c", script, str(path)], stdout=subprocess.PIPE, text=True)
    assert process.stdout is not None
    process.stdout.readline()
    return process


class TrueAlarms(unittest.TestCase):
    def alarms(self, root: Path, listed: dict, quiet: float = 700) -> list[str]:
        said: list[str] = []
        with fleetpatch.patch("quiet_seconds", return_value=quiet), fleetpatch.patch("active", return_value=["api"]), \
                fleetpatch.patch("tell_owner", side_effect=lambda _root, text: said.append(text)):
            fleet.stall_alarms(root, [listed])
        return said

    def running_check(self, root: Path) -> None:
        process = holding(clone_of(root) / ".sdlc" / "check" / "running.lock")
        assert process.stdout is not None
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)

    def test_a_silent_session_whose_clone_runs_a_check_is_no_alarm(self) -> None:
        root = make_root()
        self.running_check(root)
        self.assertEqual(self.alarms(root, row()), [])
        with fleetpatch.patch("quiet_seconds", return_value=700):
            self.assertEqual(fleet_sessions.session_state(root, "api", [row()]), "busy")

    def test_a_check_slot_that_names_the_agent_counts(self) -> None:
        root = make_root()
        slots = root / ".sdlc" / "slots"
        slots.mkdir(parents=True)
        (slots / "0.lock").write_text(json.dumps({"agent": "api", "pid": os.getpid()}))
        self.assertEqual(self.alarms(root, row()), [])

    def test_a_child_that_uses_the_processor_counts(self) -> None:
        with fleetpatch.patch("processes", return_value=[(500, 1, 0.0), (501, 500, 0.0), (502, 501, 80.0)]):
            self.assertEqual(self.alarms(make_root(), row(pid=500)), [])

    def test_no_check_and_no_working_child_alarm_with_the_evidence_and_how_to_look_first(self) -> None:
        with fleetpatch.patch("processes", return_value=[(500, 1, 0.0), (501, 500, 0.0)]):
            said = self.alarms(make_root(), row(pid=500))
        self.assertEqual(len(said), 1)
        self.assertNotIn("\n", said[0])
        for part in ("last wrote", time.strftime("%H:%M", time.localtime(time.time() - 700)), "no check", "claude attach cccccccc"):
            self.assertIn(part, said[0])
        self.assertLess(said[0].index("claude attach"), said[0].index("--force-restart"))

    def test_a_hung_ps_and_lsof_are_no_evidence(self) -> None:
        root = make_root()
        lock = clone_of(root) / ".sdlc" / "check" / "running.lock"
        lock.parent.mkdir(parents=True)
        lock.touch()
        with unittest.mock.patch.object(fleet_delivery.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)) as run:
            self.assertIsNone(fleet_delivery.working(root, "api", row(pid=500)))
        self.assertTrue(run.call_args_list)
        self.assertTrue(all(c.kwargs.get("timeout") for c in run.call_args_list))

    def test_looking_for_a_check_takes_no_lock(self) -> None:
        root = make_root()
        self.running_check(root)
        with unittest.mock.patch.object(fcntl, "flock") as flock:
            self.assertIsNotNone(fleet_delivery.working(root, "api", row()))
        flock.assert_not_called()


class Delivery(unittest.TestCase):
    """A message reaches an idle session after about two minutes unread; nothing else stops one."""

    def setUp(self) -> None:
        self.jobs = Path(tempfile.mkdtemp())
        self.root = make_root()
        self.ps = "claude --bg\n"

    def job_record(self, *, quiet: float, at: float, flight: dict | None) -> None:
        folder = self.jobs / SID[:8]
        folder.mkdir(exist_ok=True)
        (folder / "state.json").write_text(json.dumps({"inFlight": flight or {"tasks": 0, "queued": 0}}))
        os.utime(folder / "state.json", (at - quiet, at - quiet))

    def wake(self, *, age: float, to: str = "api", quiet: float | None = None, states: tuple = ("idle",),
             flight: dict | None = None, send: bool = True) -> tuple[str, int]:
        """The message is `age` seconds old and the job record unchanged for `quiet` of them when the watcher looks."""
        if send:
            bus.send((self.root, "web"), to, "hi")
        now = time.time() + age
        self.job_record(quiet=age if quiet is None else quiet, at=now, flight=flight)
        listed = [dict(row("idle"), name=f"sdlc/epic/{to}", pid=500)]
        seen = list(states)
        with unittest.mock.patch.dict(os.environ, {"SDLC_JOBS_DIR": str(self.jobs)}), \
                unittest.mock.patch.object(time, "time", return_value=now), \
                fleetpatch.patch("listed_sessions", return_value=listed), fleetpatch.patch("alive", return_value=True), \
                fleetpatch.patch("session_state", side_effect=lambda *_: seen.pop(0) if len(seen) > 1 else seen[0]), \
                fleetpatch.patch("probe", side_effect=lambda command: self.ps if command[0] == "ps" else ""), \
                fleetpatch.patch("processes", return_value=[]), fleetpatch.patch("wake_command", return_value="true"), \
                fleetpatch.patch("stop_and_wait", return_value=True) as stop, \
                fleetpatch.patch("resume_with", return_value="sent"):
            keys = [fleet_wakes.unread_key(self.root, to) or "unread:x"]
            return fleet_sessions.attempt_wake(self.root, to, "go", keys), stop.call_count

    def test_an_unread_message_resumes_an_idle_agent_after_two_minutes_and_once(self) -> None:
        self.assertEqual(self.wake(age=100), ("live", 0))
        self.assertEqual(self.wake(age=150, send=False), ("sent", 1))
        self.assertEqual(self.wake(age=1200, send=False), ("repeat", 0))

    def asked_ring(self, how: str) -> None:
        bus.send((self.root, "web"), "api", "hi")
        key = fleet_wakes.unread_key(self.root, "api")
        assert key is not None
        fleet_wakes.record(self.root, "api", [key], how)

    def test_a_ring_that_was_only_asked_for_is_not_a_delivery(self) -> None:
        self.asked_ring("asked")
        self.assertEqual(self.wake(age=60, send=False), ("pending", 0))
        self.assertEqual(self.wake(age=150, send=False), ("sent", 1))

    def test_a_ring_recorded_by_the_previous_version_still_runs_out(self) -> None:
        self.asked_ring("rung")
        self.assertEqual(self.wake(age=150, send=False), ("sent", 1))

    def test_the_orchestrator_where_the_owner_types_keeps_fifteen_minutes(self) -> None:
        self.assertEqual(self.wake(age=600, to=bus.ORCHESTRATOR), ("live", 0))
        self.assertEqual(self.wake(age=950, to=bus.ORCHESTRATOR, send=False), ("sent", 1))

    def test_unread_restart_seconds_in_fleet_json_wins_for_both(self) -> None:
        path = self.root / ".sdlc" / "fleet.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "unread_restart_seconds": 300}))
        for name in ("api", bus.ORCHESTRATOR):
            self.assertEqual(self.wake(age=200, to=name), ("live", 0), name)
            self.assertEqual(self.wake(age=350, to=name, send=False), ("sent", 1), name)

    def test_a_record_that_just_changed_means_a_turn_and_no_stop(self) -> None:
        self.assertEqual(self.wake(age=500, quiet=10), ("live", 0))

    def test_a_session_waiting_on_its_own_background_work_is_not_stopped(self) -> None:
        for flight in ({"tasks": 1, "queued": 0}, {"tasks": 0, "queued": 1}):
            self.assertEqual(self.wake(age=500, flight=flight), ("live", 0), flight)

    def test_a_session_whose_check_runs_is_not_stopped(self) -> None:
        slots = self.root / ".sdlc" / "slots"
        slots.mkdir(parents=True)
        (slots / "0.lock").write_text(json.dumps({"agent": "api", "pid": os.getpid()}))
        self.assertEqual(self.wake(age=500), ("live", 0))

    def test_an_attached_session_or_one_nobody_can_tell_about_is_not_stopped(self) -> None:
        for self.ps in (f"/usr/local/bin/claude attach {SID[:8]}\n", ""):
            self.assertEqual(self.wake(age=500), ("live", 0), self.ps)

    def test_a_turn_that_begins_before_the_stop_is_not_cut_off(self) -> None:
        self.assertEqual(self.wake(age=500, states=("idle", "busy")), ("live", 0))

    def test_busy_and_waiting_are_never_stopped(self) -> None:
        for state in ("busy", "stuck", "waiting"):
            self.assertEqual(self.wake(age=5000, states=(state,)), (state, 0))


if __name__ == "__main__":
    unittest.main()
