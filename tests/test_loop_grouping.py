"""Scheduled ticks are a schedule's, not a human's; reflect groups rows by epic and agent, not by folder name."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import record  # noqa: E402
import reflect  # noqa: E402

AT = "2026-12-01T10:00:00+00:00"


class TickTests(unittest.TestCase):
    def test_scheduled_ticks_are_not_the_owners(self) -> None:
        for text in ("Fleet hourly tick: run fleet.py orchestrate --run", "Fleet tick", "Merge check: any PR merged?"):
            row = record.from_event({"hook_event_name": "UserPromptSubmit", "prompt": text, "cwd": "/x"})
            self.assertEqual(row["by"], "schedule", text)


class GroupingTests(unittest.TestCase):
    rows = [{"kind": "cmd", "sig": "a", "ts": AT, "cwd": "sdlc", "epic": "one", "agent": "loop", "by": "model"},
            {"kind": "cmd", "sig": "b", "ts": AT, "cwd": "sdlc", "epic": "two", "agent": "loop", "by": "model"},
            {"kind": "cmd", "sig": "c", "ts": AT, "cwd": "sdlc", "by": "model"}]

    def test_the_same_folder_splits_by_epic_and_agent(self) -> None:
        self.assertEqual(sorted(reflect.summary(self.rows, [])["fleets"]), ["one/loop", "sdlc", "two/loop"])

    def test_a_fleet_filter_accepts_an_epic_or_a_folder(self) -> None:
        self.assertEqual([r["sig"] for r in reflect.only_fleet(self.rows, "two")], ["b"])
        self.assertEqual(len(reflect.only_fleet(self.rows, "sdlc")), 3)

    def test_mission_keeps_same_named_agents_of_two_epics_apart(self) -> None:
        wakes = [{"kind": "intent", "by": "fleet", "text": "Fleet: x", "ts": AT, "epic": e, "agent": "loop"} for e in ("one", "two")]
        self.assertEqual(reflect.mission(wakes)["wakes_per_agent"], {"one/loop": 1, "two/loop": 1})


if __name__ == "__main__":
    unittest.main()
