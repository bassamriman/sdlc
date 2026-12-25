"""The review hook notes which keys its event has, never their values, and records the review whatever happens to the note."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import reviewrec

EVENT = {"hook_event_name": "SubagentStop", "agent_type": "sdlc:reviewer", "cwd": "/x", "last_assistant_message": "MARKER verdict",
         "extra": {"nested": "MARKER"}}


class ReviewKeysTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = Path(tempfile.mkdtemp())
        (self.data / "telemetry.on").touch()
        patch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": str(self.data)})
        patch.start()
        self.addCleanup(patch.stop)

    def run_hook(self, event: dict) -> tuple[int, int]:
        with unittest.mock.patch.object(sys, "stdin", io.StringIO(json.dumps(event))), \
                unittest.mock.patch.object(reviewrec.st, "record_review") as recorded:
            return reviewrec.main(), recorded.call_count

    def test_the_row_holds_key_names_and_the_agent_type_only(self) -> None:
        self.assertEqual(self.run_hook(EVENT), (0, 1))
        logged = (self.data / "usage.jsonl").read_text()
        row = json.loads(logged)
        self.assertEqual((row["kind"], row["agent_type"], row["keys"]), ("review-keys", "sdlc:reviewer", sorted(EVENT)))
        self.assertNotIn("MARKER", logged)

    def test_another_agent_type_leaves_no_row_and_no_review(self) -> None:
        self.assertEqual(self.run_hook({**EVENT, "agent_type": "Explore"}), (0, 0))
        self.assertFalse((self.data / "usage.jsonl").exists())

    def test_an_unwritable_log_still_records_the_review(self) -> None:
        (self.data / "usage.jsonl").mkdir()
        self.assertEqual(self.run_hook(EVENT), (0, 1))


if __name__ == "__main__":
    unittest.main()
