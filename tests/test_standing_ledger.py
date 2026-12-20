"""The per standing agent ledger and its three dedupe layers. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import datetime as dt
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fleet_standing_ledger as ledger  # noqa: E402
from fleet_standing_sources import Report, SourceError  # noqa: E402

NOW = dt.datetime(2026, 12, 20, 12, tzinfo=dt.timezone.utc)


def rep(ident: str, target=None, fingerprint=None) -> Report:
    return Report(ident, "t", target, "broken", "n", fingerprint)


def states(entries: dict) -> dict:
    return {k: (v["state"], v.get("duplicate_of")) for k, v in entries.items()}


class Dedupe(unittest.TestCase):
    def test_known_ids_open_prs_and_same_target_or_fingerprint(self) -> None:
        entries: dict = {}
        ledger.add(entries, [rep("a", "node:1", "f1")], set(), NOW)
        ledger.add(entries, [rep("a", "node:1"), rep("b", "node:1"), rep("c", "node:2", "f1"), rep("d", "node:3"), rep("e"), rep("f")], {"d"}, NOW)
        self.assertEqual(states(entries), {"a": ("seen", None), "b": ("closed", "a"), "c": ("closed", "a"), "d": ("pr-open", None),
                                           "e": ("seen", None), "f": ("seen", None)})

    def test_a_merged_or_closed_target_can_be_reported_again(self) -> None:
        entries: dict = {}
        ledger.add(entries, [rep("a", "node:1")], set(), NOW)
        entries["a"]["state"] = "merged"
        ledger.add(entries, [rep("b", "node:1")], set(), NOW)
        self.assertEqual(entries["b"]["state"], "seen")

    def test_batch_and_daily_limit(self) -> None:
        entries: dict = {}
        ledger.add(entries, [rep(x) for x in "abcde"], set(), NOW)
        first = ledger.waiting(entries, batch=2, per_day=3, now=NOW)
        ledger.claim(entries, first, "b1", NOW)
        self.assertEqual(first, ["a", "b"])
        self.assertEqual(ledger.waiting(entries, batch=2, per_day=3, now=NOW), ["c"])
        self.assertEqual(ledger.waiting(entries, batch=2, per_day=3, now=NOW + dt.timedelta(days=1)), ["c", "d"])

    def test_a_released_batch_is_retried_once(self) -> None:
        entries: dict = {}
        ledger.add(entries, [rep("a")], set(), NOW)
        for again in (["a"], []):
            ledger.claim(entries, ["a"], "b", NOW)
            ledger.release(entries, ["a"])
            self.assertEqual(ledger.waiting(entries, batch=5, per_day=9, now=NOW), again)


class Storage(unittest.TestCase):
    def test_round_trip_and_a_corrupt_ledger_is_refused_not_emptied(self) -> None:
        path = Path(tempfile.mkdtemp()) / "a" / "ledger.json"
        self.assertEqual(ledger.load(path), {})
        ledger.save(path, {"a": {"state": "seen"}})
        self.assertEqual(ledger.load(path), {"a": {"state": "seen"}})
        path.write_text("{half")
        with self.assertRaises(SourceError):
            ledger.load(path)


class OpenPrs(unittest.TestCase):
    def ask(self, repo: str, code: int = 0, body: str = "[]"):
        done = subprocess.CompletedProcess([], code, body, "")
        with unittest.mock.patch.object(ledger.subprocess, "run", return_value=done) as run:
            return ledger.open_reports(repo, "watch"), run.call_args

    def test_report_ids_come_from_labelled_open_prs(self) -> None:
        ids, call = self.ask("o/r", body='[{"body": "fix\\nReport: a1\\nReport: b2"}, {"body": null}]')
        self.assertEqual(ids, {"a1", "b2"})
        self.assertIn("standing:watch", call.args[0])
        self.assertIn("o/r", call.args[0])

    def test_a_gh_failure_stops_the_poll(self) -> None:
        with self.assertRaises(SourceError):
            self.ask("o/r", code=1)


if __name__ == "__main__":
    unittest.main()
