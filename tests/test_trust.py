"""Trusted merges: what an unattended fleet may merge. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import gates  # noqa: E402


class AutopilotRequiresReview(unittest.TestCase):
    def test_autopilot_sets_review_require(self) -> None:
        self.assertIn("review=require", gates.encode({"autopilot": True}))

    def test_epic_can_set_review_otherwise(self) -> None:
        self.assertIn("review=off", gates.encode({"autopilot": True, "gates": {"review": "off"}}))

    def test_without_autopilot_review_stays_off(self) -> None:
        self.assertIn("review=off", gates.encode({}))


if __name__ == "__main__":
    unittest.main()
