"""Each wake is logged with what became of it, and each check run with its definition hash and step verdicts."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import check  # noqa: E402
import fleet_sessions  # noqa: E402
import reflect  # noqa: E402


class Logged(unittest.TestCase):
    def setUp(self) -> None:
        self.data = Path(tempfile.mkdtemp())
        (self.data / "telemetry.on").touch()
        patch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": str(self.data), "SDLC_AGENT_NAME": "loop", "SDLC_EPIC": "e"})
        patch.start()
        self.addCleanup(patch.stop)

    def rows(self, kind: str) -> list[dict]:
        return [r for r in reflect.read("usage") if r["kind"] == kind]


class WakeTests(Logged):
    def setUp(self) -> None:
        super().setUp()
        self.root = Path(tempfile.mkdtemp())
        (self.root / ".sdlc").mkdir()
        (self.root / ".sdlc" / "fleet.json").write_text(json.dumps({"name": "epic1", "agents": []}))

    def wake(self, state: str, returncode: int = 0) -> bool:
        ran = subprocess.CompletedProcess("", returncode, "", "")
        with unittest.mock.patch.multiple(fleet_sessions, held=lambda r: set(), session_state=lambda r, n: state,
                                          wake_command=lambda r, n, t: "true", stop_and_wait=lambda r, n: True, confirm_gone=lambda r, n: True), \
                unittest.mock.patch.object(fleet_sessions.subprocess, "run", return_value=ran):
            return fleet_sessions.wake_now(self.root, "api", "Fleet: secret words")

    def test_each_wake_records_target_epic_and_result(self) -> None:
        self.wake("stopped")
        self.wake("busy")
        self.wake("stopped", returncode=1)
        self.assertEqual([(r["agent"], r["epic"], r["result"]) for r in self.rows("wake")],
                         [("api", "epic1", "sent"), ("api", "epic1", "busy"), ("api", "epic1", "failed")])
        self.assertNotIn("secret words", (self.data / "usage.jsonl").read_text())


class CheckTests(Logged):
    def setUp(self) -> None:
        super().setUp()
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def test_a_check_run_records_the_definition_hash_and_each_verdict(self) -> None:
        stack = {"commands": {"test": "true", "typecheck": "false", "lint": None}, "check": ["test", "typecheck", "lint"]}
        self.assertFalse(check.run_checks(stack, self.data))
        row = self.rows("check")[0]
        self.assertEqual((row["steps"], row["green"], row["agent"]), ({"test": "pass", "typecheck": "fail"}, False, "loop"))
        self.assertEqual(row["definition"], check.definition_hash(stack))
        self.assertNotEqual(row["definition"], check.definition_hash({**stack, "check": ["test"]}))

    def test_reflect_summarises_them(self) -> None:
        check.run_checks({"commands": {"test": "true"}, "check": ["test"]}, self.data)
        loop = reflect.summary(reflect.read("usage"), [])["loop"]
        self.assertEqual(loop["checks"], {"green": 1, "red": 0, "definitions": 1})


if __name__ == "__main__":
    unittest.main()
