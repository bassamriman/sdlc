"""The feedback loop closes itself: failures, fleet prompts, resolved feedback, windows, mission metrics, version drift."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import record  # noqa: E402


class FailureTests(unittest.TestCase):
    def failure(self, tool: str, tool_input: dict) -> dict | None:
        return record.from_event({"hook_event_name": "PostToolUseFailure", "tool_name": tool, "tool_input": tool_input, "error": "Exit code 1", "cwd": "/x"})

    def test_a_failed_command_is_recorded_as_not_ok(self) -> None:
        row = self.failure("Bash", {"command": "uv run pytest -x"})
        self.assertEqual((row["kind"], row["sig"], row["ok"]), ("cmd", "uv run", False))

    def test_a_failed_skill_is_recorded_as_not_ok(self) -> None:
        row = self.failure("Skill", {"skill": "sdlc:check"})
        self.assertEqual((row["kind"], row["skill"], row["ok"]), ("skill", "sdlc:check", False))

    def test_the_failure_event_is_wired_to_record(self) -> None:
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["PostToolUseFailure"]
        matchers = [entry["matcher"] for entry in hooks if any("record.py" in h["command"] for h in entry["hooks"])]
        self.assertEqual(matchers, ["Skill|Bash"])


if __name__ == "__main__":
    unittest.main()
