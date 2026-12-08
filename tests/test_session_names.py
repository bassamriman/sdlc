"""Fleet sessions keep their sdlc/<epic>/<agent> name across wakes. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import io
import json
import subprocess
import unittest
import unittest.mock

from test_fleet_slices import ROOT, bus, fleet, make_root

SID = "abcdef12-0000-4000-8000-000000000000"
OTHER = {"sessionId": "someone-else", "name": "unrelated", "status": "busy"}


def known_root():
    """A fleet whose agent api has a recorded session id."""
    root = make_root()
    (root / bus.ORCHESTRATOR).mkdir()
    (root / bus.ORCHESTRATOR / "sessions.json").write_text(json.dumps({"api": SID}))
    return root


def listing(rows):
    return unittest.mock.patch.object(fleet, "listed_sessions", return_value=rows)


class WakeFlags(unittest.TestCase):
    def test_a_session_without_a_job_record_is_resumed_with_its_launch_flags(self) -> None:
        root = known_root()
        with listing([OTHER]):
            command = fleet.wake_command(root, "api", "go")
        self.assertIn(f"claude --resume {SID} --bg --name sdlc/epic/api", command)
        for flag in ("--add-dir", "--model", "--effort", "--permission-mode auto"):
            self.assertIn(flag, command)
        self.assertTrue(command.endswith(" go"))

    def test_a_listed_session_is_resumed_bare_because_flags_fork_a_copy(self) -> None:
        root = known_root()
        for title in ("sdlc/epic/api", "fix the payment form"):
            with listing([OTHER, {"sessionId": SID, "name": title}]):
                self.assertTrue(fleet.wake_command(root, "api", "go").endswith(f"claude --resume {SID} --bg go"), title)

    def test_an_empty_listing_proves_nothing_so_the_resume_stays_bare(self) -> None:
        root = known_root()
        with listing([]):
            self.assertTrue(fleet.wake_command(root, "api", "go").endswith(f"claude --resume {SID} --bg go"))

    def test_the_orchestrator_gets_its_name_back_too(self) -> None:
        root = known_root()
        (root / bus.ORCHESTRATOR / "sessions.json").write_text(json.dumps({bus.ORCHESTRATOR: SID}))
        with listing([OTHER]):
            self.assertIn("--bg --name sdlc/epic/orchestrator", fleet.wake_command(root, bus.ORCHESTRATOR, "go"))


if __name__ == "__main__":
    unittest.main()
