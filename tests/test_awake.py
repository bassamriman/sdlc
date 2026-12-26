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

import fleet_delivery
import fleet_sessions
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


if __name__ == "__main__":
    unittest.main()
