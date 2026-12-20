"""A session listed busy whose turn ended is stuck: wake stops it, waits, and resumes it. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from test_fleet_slices import fleet, make_root
import fleetpatch  # noqa: E402

SID = "aaaaaaaa-1111-2222-3333-444444444444"


def setUpModule() -> None:
    """These tests wake and check in-process; the rows they write go to a scratch folder, never the developer's log."""
    scratch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()})
    scratch.start()
    unittest.addModuleCleanup(scratch.stop)


def busy_row() -> dict:
    return {"sessionId": SID, "id": SID[:8], "name": "sdlc/epic/api", "status": "busy", "state": "done", "pid": 1}


class StuckBusy(unittest.TestCase):
    def jobs(self, quiet: float) -> Path:
        """A jobs folder whose record for the session last changed `quiet` seconds ago."""
        folder = Path(tempfile.mkdtemp())
        record = folder / SID[:8]
        record.mkdir()
        (record / "timeline.jsonl").write_text("{}\n")
        stamp = fleet.time.time() - quiet
        os.utime(record / "timeline.jsonl", (stamp, stamp))
        return folder

    def state(self, quiet: float, **spec) -> str:
        root = make_root()
        if spec:
            path = root / ".sdlc" / "fleet.json"
            path.write_text(json.dumps({**json.loads(path.read_text()), **spec}))
        with unittest.mock.patch.dict(os.environ, {"SDLC_JOBS_DIR": str(self.jobs(quiet))}), \
                fleetpatch.patch("alive", return_value=True):
            return fleet.session_state(root, "api", [busy_row()])

    def test_busy_with_recent_output_is_busy(self) -> None:
        self.assertEqual(self.state(5), "busy")

    def test_busy_with_no_output_past_the_limit_is_stuck(self) -> None:
        self.assertEqual(self.state(700), "stuck")

    def test_the_limit_is_configurable_in_fleet_json(self) -> None:
        self.assertEqual((self.state(60, stuck_seconds=30), self.state(60, stuck_seconds=120)), ("stuck", "busy"))

    def test_a_busy_session_without_a_job_record_is_never_called_stuck(self) -> None:
        root = make_root()
        with unittest.mock.patch.dict(os.environ, {"SDLC_JOBS_DIR": tempfile.mkdtemp()}):
            self.assertEqual(fleet.session_state(root, "api", [busy_row()]), "busy")

    def test_wake_stops_waits_and_resumes_a_stuck_session(self) -> None:
        root = make_root()
        with fleetpatch.patch("session_state", return_value="stuck"), \
                fleetpatch.patch("wake_command", return_value="true"), \
                fleetpatch.patch("stop_and_wait", return_value=True) as stop, \
                unittest.mock.patch.object(fleet.subprocess, "run") as ran:
            ran.return_value.returncode, ran.return_value.stdout, ran.return_value.stderr = 0, "", ""
            self.assertTrue(fleet.wake_now(root, "api", "go"))
        stop.assert_called_once()

    def test_a_stuck_session_that_will_not_stop_is_not_resumed(self) -> None:
        root = make_root()
        with fleetpatch.patch("session_state", return_value="stuck"), \
                fleetpatch.patch("wake_command", return_value="true"), \
                fleetpatch.patch("stop_and_wait", return_value=False), \
                unittest.mock.patch.object(fleet.subprocess, "run") as ran:
            self.assertFalse(fleet.wake_now(root, "api", "go"))
        ran.assert_not_called()

    def test_broadcast_wake_leaves_a_stuck_session_alone(self) -> None:
        root = make_root()
        with fleetpatch.patch("session_state", return_value="stuck"), \
                fleetpatch.patch("wake_now", return_value=True) as wake, \
                fleetpatch.patch("active", return_value=["api"]):
            self.assertEqual(fleet.wake_active(root, run=True), {"woken": []})
        wake.assert_not_called()

    def test_a_targeted_wake_with_a_reason_reaches_a_stuck_session(self) -> None:
        root = make_root()
        current = {"running": [{"name": "api", "status": "pr-open", "cannot_land_until": []}]}
        with fleetpatch.patch("session_state", return_value="stuck"), \
                fleetpatch.patch("wake_reasons", return_value=["x"]), \
                fleetpatch.patch("wake_now", return_value=True) as wake:
            self.assertEqual(fleet.wake_waiting(root, current, run=True), (["api"], []))
        wake.assert_called_once()


if __name__ == "__main__":
    unittest.main()
