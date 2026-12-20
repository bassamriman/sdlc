"""Every PreToolUse deny, ask or block leaves a row naming the hook, the decision, a short reason, the agent and the epic."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


class DecisionLogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data, self.cwd = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        (self.data / "telemetry.on").touch()
        subprocess.run(["git", "init", "-q"], cwd=self.cwd, check=True)
        clean = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}
        self.env = {**clean, "SDLC_DATA_DIR": str(self.data), "SDLC_AGENT_NAME": "loop", "SDLC_EPIC": "e"}

    def pre(self, event: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(SCRIPTS / "dispatch.py"), "PreToolUse"], cwd=self.cwd, input=event,
                              capture_output=True, text=True, env=self.env)

    def bash(self, command: str) -> str:
        return json.dumps({"cwd": str(self.cwd), "tool_name": "Bash", "tool_input": {"command": command}})

    def rows(self) -> list[dict]:
        log = self.data / "usage.jsonl"
        lines = log.read_text().splitlines() if log.exists() else []
        return [r for r in map(json.loads, lines) if r["kind"] == "decision"]

    def test_an_ask_is_logged_with_hook_reason_agent_and_epic(self) -> None:
        self.pre(self.bash("git push origin x"))
        row = self.rows()[0]
        self.assertEqual((row["hook"], row["decision"], row["reason"], row["agent"], row["epic"]), ("guard", "ask", "sdlc: confirm push", "loop", "e"))

    def test_a_block_by_exit_code_is_logged_and_still_blocks(self) -> None:
        (self.cwd / ".sdlc").mkdir()
        out = self.pre(self.bash('git commit -m "secret-token-123"'))
        self.assertEqual(out.returncode, 2)
        row = self.rows()[0]
        self.assertEqual((row["hook"], row["decision"]), ("guard", "block"))
        self.assertNotIn("secret-token-123", json.dumps(row))
        self.assertLessEqual(len(row["reason"]), 160)

    def test_a_silent_pass_writes_no_decision(self) -> None:
        self.pre(self.bash("ls"))
        self.assertEqual(self.rows(), [])


if __name__ == "__main__":
    unittest.main()
