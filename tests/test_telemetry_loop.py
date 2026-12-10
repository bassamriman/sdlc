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
import reflect  # noqa: E402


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


class FleetPromptTests(unittest.TestCase):
    def prompt(self, text: str, env: dict | None = None) -> dict | None:
        with unittest.mock.patch.dict(os.environ, env or {}):
            return record.from_event({"hook_event_name": "UserPromptSubmit", "prompt": text, "cwd": "/x", "session_id": "s"})

    def test_prompts_sent_by_the_fleet_are_tagged_fleet_not_human(self) -> None:
        for text in ("Fleet: new message for you; act on it, then /sdlc:save.", "Fleet orchestrator: base moved. Then continue.",
                     "You are fleet agent wake of epic e. Start with /sdlc:init.", "You are the orchestrator of epic e at /r. Run /sdlc:orchestrate"):
            row = self.prompt(text)
            self.assertEqual((row["kind"], row["by"]), ("intent", "fleet"), text)

    def test_a_human_prompt_stays_human(self) -> None:
        self.assertEqual(self.prompt("boot the service")["by"], "human")

    def test_rows_inside_a_fleet_name_their_agent_and_epic(self) -> None:
        row = self.prompt("boot the service", {"SDLC_AGENT_NAME": "wake", "SDLC_EPIC": "e1"})
        self.assertEqual((row["agent"], row["epic"]), ("wake", "e1"))
        self.assertNotIn("agent", self.prompt("boot the service", {"SDLC_AGENT_NAME": "", "SDLC_EPIC": ""}))


class ResolvedFeedbackTests(unittest.TestCase):
    def setUp(self) -> None:
        patch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()})
        patch.start()
        self.addCleanup(patch.stop)

    def listed(self, show_all: bool = False) -> list[dict]:
        return reflect.summary([], reflect.read("feedback"), show_all=show_all)["feedback"]

    def test_resolving_an_entry_closes_it_and_keeps_its_reference(self) -> None:
        record.feedback(["wake fails on busy", "fleet"])
        record.feedback(["disk full", "fleet"])
        first = self.listed()[0]["id"]
        self.assertIn("resolved", record.resolve([first, "PR #9"]))
        self.assertEqual([f["text"] for f in self.listed()], ["disk full"])
        every = {f["text"]: f.get("resolved_by") for f in self.listed(show_all=True)}
        self.assertEqual(every, {"wake fails on busy": "PR #9", "disk full": None})

    def test_an_unknown_id_writes_nothing(self) -> None:
        record.feedback(["x"])
        self.assertIn("no feedback", record.resolve(["deadbeef", "PR #1"]))
        self.assertEqual(len(reflect.read("feedback")), 1)

    def test_resolution_rows_are_not_listed_as_feedback(self) -> None:
        record.feedback(["x"])
        record.resolve([self.listed()[0]["id"], "abc1234"])
        self.assertEqual([f["kind"] for f in reflect.read("feedback")], ["feedback", "resolution"])
        self.assertEqual(self.listed(show_all=True)[0]["resolved_by"], "abc1234")
        self.assertEqual(len(self.listed(show_all=True)), 1)


if __name__ == "__main__":
    unittest.main()
