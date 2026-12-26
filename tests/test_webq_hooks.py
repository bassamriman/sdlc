"""Hook latency: timed without changing what a gate says, and summarised by reflect against a 50 ms budget."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


class HookTimingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = Path(tempfile.mkdtemp())
        self.cwd = Path(tempfile.mkdtemp())
        clean = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}
        self.env = {**clean, "SDLC_DATA_DIR": str(self.data)}

    def script(self, name: str, *args: str, stdin: str = "", **env: str):
        return subprocess.run([sys.executable, str(SCRIPTS / name), *args], cwd=self.cwd, input=stdin, capture_output=True, text=True, env={**self.env, **env})

    def timed(self) -> list[dict]:
        return [json.loads(line) for log in self.data.glob("hooks-*.jsonl") for line in log.read_text().splitlines()]

    def event(self, command: str) -> str:
        return json.dumps({"cwd": str(self.cwd), "tool_name": "Bash", "tool_input": {"command": command}})

    def test_guard_isolate_and_nudge_are_timed_when_telemetry_is_on(self) -> None:
        self.script("record.py", "on")
        self.script("guard.py", stdin=self.event("ls"))
        self.script("isolate.py", stdin=self.event("ls"))
        self.script("bus.py", "nudge")
        self.script("bus.py", "deliver", stdin="{}")
        self.assertEqual([name for r in self.timed() for name in r["checks"]], ["guard", "isolate", "nudge", "deliver"])
        self.assertTrue(all(r["ms"] > 0 for r in self.timed()))

    def test_nothing_is_written_when_telemetry_is_off(self) -> None:
        self.script("guard.py", stdin=self.event("ls"))
        self.assertEqual(self.timed(), [])

    def test_a_gate_that_blocks_still_blocks_when_the_log_cannot_be_written(self) -> None:
        self.script("record.py", "on")
        (self.data / time.strftime("hooks-%Y-%m.jsonl", time.gmtime())).mkdir()
        self.assertEqual(self.script("guard.py", stdin="{bad").returncode, 2)
        ok = self.script("guard.py", stdin=self.event("ls"))
        self.assertEqual((ok.returncode, ok.stdout, ok.stderr), (0, "", ""))

    def test_a_decision_on_stdout_is_unchanged_by_timing(self) -> None:
        command = self.event("git push origin x")
        off = self.script("guard.py", stdin=command).stdout
        self.script("record.py", "on")
        self.assertEqual(self.script("guard.py", stdin=command).stdout, off)
        self.assertIn("permissionDecision", off)

    def rows(self, hook: str, version: str, values: list[float]) -> str:
        return "".join(json.dumps({"ts": datetime.now(timezone.utc).isoformat(), "v": version, "kind": "hook", "hook": hook, "ms": ms}) + "\n" for ms in values)

    def test_reflect_reports_p95_against_the_budget_from_old_rows(self) -> None:
        (self.data / "hooks.jsonl").write_text(
            self.rows("guard", "1.0", [20] * 20) + self.rows("guard", "1.1", [30] * 18 + [80, 90]) + self.rows("nudge", "1.1", [10, 12]))
        latency = json.loads(self.script("reflect.py").stdout)["hook_latency"]
        self.assertEqual(latency["budget_ms"], 50)
        untimed = {"cpu_ms": None, "previous_cpu_ms": None, "regressed": False, "previous_commit": None}
        self.assertEqual(latency["hooks"]["guard"], {"count": 20, "p95_ms": 80, "max_ms": 90, "over_budget": True, "commit": "1.1", **untimed})
        self.assertEqual(latency["hooks"]["nudge"], {"count": 2, "p95_ms": 12, "max_ms": 12, "over_budget": False, "commit": "1.1", **untimed})

    def test_malformed_timing_rows_are_ignored(self) -> None:
        (self.data / "hooks.jsonl").write_text(
            json.dumps({"ts": datetime.now(timezone.utc).isoformat(), "kind": "hook", "hook": "guard", "ms": "slow"}) + "\n[1]\n" + self.rows("guard", "1.0", [5]))
        self.assertEqual(json.loads(self.script("reflect.py").stdout)["hook_latency"]["hooks"]["guard"]["count"], 1)


if __name__ == "__main__":
    unittest.main()
