"""An agent blocked on a human for over 10 minutes notifies the owner once, naming the session to open. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from test_fleet_slices import fleet, make_root

SID = "bbbbbbbb-1111-2222-3333-444444444444"


def waiting_row(**extra) -> dict:
    return {"sessionId": SID, "id": SID[:8], "name": "sdlc/epic/api", "status": "waiting", "waitingFor": "permission prompt", "state": "blocked", **extra}


class StallAlarm(unittest.TestCase):
    def alarms(self, row: dict, quiet: float | None, root=None, repeat: int = 1) -> list[str]:
        root = root or make_root()
        said: list[str] = []
        with unittest.mock.patch.object(fleet, "quiet_seconds", return_value=quiet), \
                unittest.mock.patch.object(fleet, "tell_owner", side_effect=lambda _root, text: said.append(text)), \
                unittest.mock.patch.object(fleet, "active", return_value=["api"]):
            for _ in range(repeat):
                fleet.stall_alarms(root, [row])
        return said

    def test_waiting_over_ten_minutes_names_the_session_and_what_it_waits_for(self) -> None:
        said = self.alarms(waiting_row(), 700)
        self.assertEqual(len(said), 1)
        self.assertIn("sdlc/epic/api", said[0])
        self.assertIn("permission prompt", said[0])

    def test_waiting_under_ten_minutes_is_quiet(self) -> None:
        self.assertEqual(self.alarms(waiting_row(), 120), [])

    def test_the_same_stall_is_announced_once(self) -> None:
        self.assertEqual(len(self.alarms(waiting_row(), 700, repeat=3)), 1)

    def test_a_busy_session_is_not_a_stall(self) -> None:
        self.assertEqual(self.alarms(waiting_row(status="busy"), 700), [])

    def test_a_session_without_a_job_record_is_not_a_stall(self) -> None:
        self.assertEqual(self.alarms(waiting_row(), None), [])

    def test_an_empty_listing_tells_nobody_and_forgets_nothing(self) -> None:
        root = make_root()
        self.alarms(waiting_row(), 700, root=root)
        said = self.alarms(waiting_row(), 700, root=root)  # already told
        with unittest.mock.patch.object(fleet, "active", return_value=["api"]):
            self.assertEqual(fleet.stall_alarms(root, []), [])
        self.assertEqual((said, self.alarms(waiting_row(), 700, root=root)), ([], []))

    def test_a_row_without_ids_has_no_quiet_time(self) -> None:
        self.assertIsNone(fleet.quiet_seconds({"sessionId": None}))

    def test_the_watcher_tick_checks_for_stalls(self) -> None:
        root = make_root()
        with unittest.mock.patch.object(fleet, "stall_alarms") as alarms, \
                unittest.mock.patch.object(fleet, "listed_sessions", return_value=[]), \
                unittest.mock.patch.object(fleet, "watch_signature", return_value="s|a=x|unread=0"):
            fleet.watch_tick(root, "s|a=x|unread=0", False)
        alarms.assert_called_once()

    def test_tell_owner_logs_even_without_a_desktop(self) -> None:
        root = make_root()
        with unittest.mock.patch.object(fleet.shutil, "which", return_value=None):
            fleet.tell_owner(root, "open it")
        self.assertIn("open it", (root / "orchestrator" / "stalls.log").read_text())


if __name__ == "__main__":
    unittest.main()
