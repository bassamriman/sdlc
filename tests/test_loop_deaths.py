"""A turn lost to an API error, a session that ends and an auto-mode refusal each leave a row; no command or message text is kept."""
from __future__ import annotations

import json
import os
import sys
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import record  # noqa: E402


def logged(event: dict) -> dict:
    with unittest.mock.patch.dict(os.environ, {"SDLC_AGENT_NAME": "loop", "SDLC_EPIC": "e"}):
        return record.from_event({"cwd": "/x", "session_id": "s", **event}) or {}


class DeathTests(unittest.TestCase):
    def test_an_api_error_is_a_death_with_its_error_type_only(self) -> None:
        row = logged({"hook_event_name": "StopFailure", "error": "rate_limit", "last_assistant_message": "private"})
        self.assertEqual((row["kind"], row["error"], row["agent"], row["epic"]), ("death", "rate_limit", "loop", "e"))
        self.assertNotIn("private", json.dumps(row))

    def test_a_death_names_its_session_and_a_helper_agent_by_its_id(self) -> None:
        helper = logged({"hook_event_name": "StopFailure", "error": "rate_limit", "agent_id": "a1b2"})
        self.assertEqual((helper["sid"], helper["agent_id"], helper["agent"]), ("s", "a1b2", "loop"))
        own = logged({"hook_event_name": "StopFailure", "error": "rate_limit"})
        self.assertNotIn("agent_id", own)

    def test_a_session_end_keeps_its_reason(self) -> None:
        row = logged({"hook_event_name": "SessionEnd", "reason": "other"})
        self.assertEqual((row["kind"], row["reason"]), ("session_end", "other"))

    def test_classifier_denials_are_told_apart(self) -> None:
        cases = (("Auto mode could not evaluate this action and is blocking it for safety", "no-verdict", ""),
                 ("Classifier unavailable, try again", "unavailable", ""),
                 ("Denied [Destructive or Unwanted Actions] because", "verdict", "Destructive or Unwanted Actions"))
        for reason, outcome, policy in cases:
            row = logged({"hook_event_name": "PermissionDenied", "tool_name": "Bash", "tool_input": {"command": "rm -rf secretdir"}, "reason": reason})
            self.assertEqual((row["kind"], row["outcome"], row["policy"], row["sig"]), ("denial", outcome, policy, "rm"), reason)
            self.assertNotIn("secretdir", json.dumps(row))

    def test_the_three_events_are_wired_to_record(self) -> None:
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
        for name in ("StopFailure", "SessionEnd", "PermissionDenied"):
            self.assertTrue(any("record.py" in h["command"] for entry in hooks.get(name, []) for h in entry["hooks"]), name)


if __name__ == "__main__":
    unittest.main()
