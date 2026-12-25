"""Who wrote a prompt: the owner, or one of the machines that type into a session."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import mission
import record

LONG = "please look at the failing run again and report back what you find"


def by(text: str) -> str:
    return (record.from_event({"hook_event_name": "UserPromptSubmit", "prompt": text, "cwd": "/x", "session_id": "s"}) or {})["by"]


def intent(text: str, sid: str = "s") -> dict:
    return {"kind": "intent", "by": "human", "text": text, "sid": sid, "ts": "2026-12-01T10:00:00+00:00"}


class OriginTests(unittest.TestCase):
    def test_each_machine_prefix_has_its_origin(self) -> None:
        origins = {"fleet": ("Fleet: new message", "Fleet orchestrator: base moved", "You are fleet agent api", "You are the orchestrator of epic e"),
                   "schedule": ("Fleet tick", "Fleet hourly tick", "Merge check: any?", "Scheduled 30-minute fleet check for epic x"),
                   "notice": ("[Cross-session delivery notice]",),
                   "peer": ("orchestrator to api: merge main", "You were restarted, continue")}
        for origin, texts in origins.items():
            self.assertEqual({by(t) for t in texts}, {origin}, texts)

    def test_anything_else_is_the_owner(self) -> None:
        self.assertEqual(by("boot the service"), "human")


class RepeatedTests(unittest.TestCase):
    def test_a_short_answer_typed_often_stays_the_owners(self) -> None:
        self.assertEqual(len(mission.owner_rows([intent("yes")] * 4)), 4)

    def test_a_long_text_repeated_three_times_in_a_session_is_machine_written(self) -> None:
        self.assertEqual(mission.owner_rows([intent(LONG)] * 4), [])
        self.assertEqual(len(mission.owner_rows([intent(LONG)] * 2)), 2)
        self.assertEqual(len(mission.owner_rows([intent(LONG, sid) for sid in "abc"])), 3, "once in each of three sessions")

    def test_machine_rows_are_not_the_owners_and_typed_verbs_are(self) -> None:
        rows = [{**intent("x"), "by": "schedule"}, {"kind": "skill", "by": "human", "skill": "sdlc:pr", "ts": intent("x")["ts"]}]
        self.assertEqual([r["kind"] for r in mission.owner_rows(rows)], ["skill"])


if __name__ == "__main__":
    unittest.main()
