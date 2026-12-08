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


def rename(root, rows_by_call, *args):
    """Run `fleet.py rename`, with the session list changing between calls; returns (exit code, output, claude calls, wake calls)."""
    calls = []

    def ran(cmd, *a, **k):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    left = list(rows_by_call)
    out = io.StringIO()
    with unittest.mock.patch.object(fleet, "listed_sessions", side_effect=lambda: left.pop(0) if len(left) > 1 else left[0]), \
            unittest.mock.patch.object(fleet.subprocess, "run", side_effect=ran), \
            unittest.mock.patch.object(fleet, "wake_now", return_value=True) as wake, contextlib.redirect_stdout(out):
        code = fleet.main(["rename", *args])
    return code, out.getvalue(), calls, wake


class Rename(unittest.TestCase):
    def setUp(self) -> None:
        self.root = known_root()
        patch = unittest.mock.patch.dict(fleet.os.environ, {"SDLC_FLEET_ROOT": str(self.root)})
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_retitled_stopped_session_loses_its_job_record_and_is_woken(self) -> None:
        retitled = [OTHER, {"sessionId": SID, "name": "fix the payment form"}]
        code, _, calls, wake = rename(self.root, [retitled, [OTHER]], "api", "--run")
        self.assertEqual(code, 0)
        self.assertEqual(calls, [["claude", "rm", SID[:8]]])
        wake.assert_called_once()

    def test_sessions_that_cannot_be_listed_are_an_error_not_nothing_to_do(self) -> None:
        code, out, calls, wake = rename(self.root, [[]], "api", "--run")
        self.assertEqual((code, calls), (1, []))
        self.assertIn("cannot list sessions", out)
        wake.assert_not_called()

    def test_a_listing_that_fails_after_the_removal_does_not_wake_the_session_bare(self) -> None:
        code, out, _, wake = rename(self.root, [[OTHER, {"sessionId": SID, "name": "x"}], []], "api", "--run")
        self.assertEqual(code, 1)
        self.assertIn("unconfirmed", out)
        wake.assert_not_called()

    def test_a_process_that_does_not_stop_keeps_its_job_record(self) -> None:
        with unittest.mock.patch.object(fleet, "alive", return_value=True), unittest.mock.patch.object(fleet, "stop_and_wait", return_value=False):
            code, _, calls, wake = rename(self.root, [[{"sessionId": SID, "name": "x", "pid": 1}]], "api", "--run")
        self.assertEqual((code, calls), (1, []))
        wake.assert_not_called()

    def test_an_unknown_agent_is_refused_and_the_orchestrator_is_accepted(self) -> None:
        self.assertEqual(rename(self.root, [[OTHER]], "nobody", "--run")[0], 2)
        (self.root / bus.ORCHESTRATOR / "sessions.json").write_text(json.dumps({bus.ORCHESTRATOR: SID}))
        _, out, _, _ = rename(self.root, [[{"sessionId": SID, "name": "x"}]], bus.ORCHESTRATOR)
        self.assertIn("sdlc/epic/orchestrator", out)

    def test_without_run_it_only_prints_the_plan(self) -> None:
        code, out, calls, wake = rename(self.root, [[OTHER, {"sessionId": SID, "name": "fix the payment form"}]], "api")
        self.assertEqual((code, calls), (0, []))
        self.assertIn("fix the payment form", out)
        wake.assert_not_called()

    def test_a_busy_session_is_never_touched(self) -> None:
        code, out, calls, wake = rename(self.root, [[{"sessionId": SID, "name": "fix the payment form", "status": "busy"}]], "api", "--run")
        self.assertEqual((code, calls), (1, []))
        self.assertIn("busy", out)
        wake.assert_not_called()

    def test_a_session_that_has_its_name_is_left_alone(self) -> None:
        code, _, calls, wake = rename(self.root, [[{"sessionId": SID, "name": "sdlc/epic/api"}]], "api", "--run")
        self.assertEqual((code, calls), (0, []))
        wake.assert_not_called()

    def test_a_refused_removal_still_wakes_the_session_and_reports_failure(self) -> None:
        retitled = [OTHER, {"sessionId": SID, "name": "fix the payment form"}]
        code, out, _, wake = rename(self.root, [retitled], "api", "--run")
        self.assertEqual(code, 1)
        self.assertIn("still listed", out)
        wake.assert_called_once()

    def test_a_held_agent_is_refused(self) -> None:
        (self.root / bus.ORCHESTRATOR / "held.json").write_text(json.dumps(["api"]))
        code, _, calls, wake = rename(self.root, [[OTHER, {"sessionId": SID, "name": "x"}]], "api", "--run")
        self.assertEqual((code, calls), (2, []))
        wake.assert_not_called()


class Docs(unittest.TestCase):
    def test_the_reference_names_the_cause_and_the_remedy(self) -> None:
        text = (ROOT / "skills" / "fleet" / "references" / "fleet.md").read_text()
        self.assertIn("fleet.py rename", text)
        self.assertIn("job record", text)
        self.assertNotIn("nothing can rename a session after launch", text)

    def test_the_sessions_skill_points_at_rename_and_stays_short(self) -> None:
        text = (ROOT / "skills" / "sessions" / "SKILL.md").read_text()
        self.assertIn("rename <agent>", text)
        self.assertLess(len(text.splitlines()), 30)


if __name__ == "__main__":
    unittest.main()
