"""A merged PR closes the feedback its design doc cites: `record.py resolve <id> --by <pr>`, run by pr done and the orchestrate finish."""
from __future__ import annotations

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


class ResolveByTests(unittest.TestCase):
    def setUp(self) -> None:
        patch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()})
        patch.start()
        self.addCleanup(patch.stop)
        record.feedback(["wake fails", "wake"])
        self.id = record.feedback_id(reflect.read("feedback")[0])

    def test_by_names_the_pr(self) -> None:
        record.resolve([self.id, "--by", "https://github.com/o/r/pull/3"])
        entry, = reflect.summary([], reflect.read("feedback"), show_all=True)["feedback"]
        self.assertEqual(entry["resolved_by"], "https://github.com/o/r/pull/3")

    def test_a_second_resolve_writes_nothing(self) -> None:
        record.resolve([self.id, "--by", "pr1"])
        self.assertIn("already", record.resolve([self.id, "--by", "pr2"]))
        self.assertEqual(len(reflect.read("feedback")), 2)

    def test_by_without_a_value_is_usage(self) -> None:
        self.assertIn("usage", record.resolve([self.id, "--by"]))


class SkillsCloseFeedbackTests(unittest.TestCase):
    def test_pr_done_and_the_orchestrate_finish_resolve_cited_ids(self) -> None:
        for skill in ("pr", "orchestrate"):
            text = (ROOT / "skills" / skill / "SKILL.md").read_text()
            self.assertRegex(text, r"record\.py\" resolve <id> --by", skill)
            self.assertIn("Feedback:", text, skill)
            self.assertLessEqual(len(text.splitlines()), 30, skill)

    def test_the_design_record_says_where_ids_are_cited(self) -> None:
        self.assertIn("Feedback: <id>", (ROOT / "skills" / "check" / "references" / "record.md").read_text())


if __name__ == "__main__":
    unittest.main()
