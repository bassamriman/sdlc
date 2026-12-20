"""A merge the fleet sees is logged once, with GitHub's open-to-merge time, and the mission block counts it."""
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

import merges  # noqa: E402
import reflect  # noqa: E402

URL = "https://github.com/o/r/pull/7"
MERGED = json.dumps({"state": "MERGED", "createdAt": "2026-12-01T10:00:00Z", "mergedAt": "2026-12-01T11:30:00Z"})


class MergeLogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data, self.root = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        (self.data / "telemetry.on").touch()
        patch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": str(self.data), "SDLC_AGENT_NAME": "orchestrator"})
        patch.start()
        self.addCleanup(patch.stop)

    def see(self, answer: str) -> int:
        with unittest.mock.patch.object(merges, "gh_out", return_value=answer) as gh:
            merges.seen(self.root, merges.Merge("epic1", "api", self.root / "api" / "repo", URL))
        return gh.call_count

    def rows(self) -> list[dict]:
        return [r for r in reflect.read("usage") if r["kind"] == "merge"]

    def test_logged_once_with_the_time_github_reports(self) -> None:
        self.see(MERGED)
        self.assertEqual(self.see(MERGED), 0, "a logged merge is not asked about again")
        row, = self.rows()
        self.assertEqual((row["agent"], row["epic"], row["url"], row["minutes"], row["cwd"]), ("api", "epic1", URL, 90.0, "repo"))

    def test_an_open_pr_or_a_gh_failure_logs_nothing_and_is_retried(self) -> None:
        self.see(json.dumps({"state": "OPEN"}))
        self.see("")
        self.assertEqual(self.rows(), [])
        self.see(MERGED)
        self.assertEqual(len(self.rows()), 1)

    def test_mission_counts_it_without_pr_done_and_never_twice(self) -> None:
        at = lambda minute, **row: {"ts": f"2026-12-01T11:{minute:02}:00+00:00", "agent": "api", **row}
        merge = at(31, kind="merge", url=URL, minutes=90.0)
        done = at(32, kind="skill", by="model", skill="sdlc:pr", args="done", ok=True)
        for rows in ([merge], [merge, done], [at(0, kind="pr", event="open", url=URL), done, merge]):
            mission = reflect.mission(rows)
            self.assertEqual((mission["merged_prs"], mission["pr_open_to_merge_minutes"]["each"]), (1, [90.0]), rows)


if __name__ == "__main__":
    unittest.main()
