"""Report adapters of standing agents. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fleet_standing_config as config  # noqa: E402
import fleet_standing_sources as sources  # noqa: E402
import record  # noqa: E402

DSN = "postgresql://reader.ref:p%40ss-s3cret@db.example.test:6543/postgres"
SQL = config.SupabaseSql("FEEDBACK_DB_URL", "select * from reports")


def write(rows: list) -> str:
    path = Path(tempfile.mkdtemp()) / "f.jsonl"
    path.write_text("".join(r if isinstance(r, str) else json.dumps(r) + "\n" for r in rows))
    return str(path)


def read(path: str) -> list:
    return sources.fetch(config.Jsonl(path), Path("/"))


class Jsonl(unittest.TestCase):
    def test_feedback_log_rows_skip_the_resolved_ones(self) -> None:
        kept = {"ts": "2026-12-01", "kind": "feedback", "text": "slow hook", "about": "fleet"}
        gone = {"ts": "2026-12-02", "kind": "feedback", "text": "fixed one"}
        rows = read(write([kept, gone, {"kind": "resolution", "of": record.feedback_id(gone)}, "half a li"]))
        self.assertEqual([(r.id, r.reason, r.note, r.target, r.about) for r in rows], [(record.feedback_id(kept), "feedback", "slow hook", None, "fleet")])

    def test_generic_rows_keep_their_fields(self) -> None:
        (row,) = read(write([{"id": 7, "at": "t", "target": "node:a", "reason": "wrong", "note": "x" * 5000, "fingerprint": "f1"}]))
        self.assertEqual((row.id, row.target, row.reason, row.fingerprint, len(row.note)), ("7", "node:a", "wrong", "f1", 2000))

    def test_a_missing_file_is_no_reports(self) -> None:
        self.assertEqual(read("/nope/f.jsonl"), [])


class Supabase(unittest.TestCase):
    def fetch(self, dsn=DSN, run=None, psql="/bin/psql"):
        calls = []

        def fake(argv, **kw):
            calls.append((argv, kw["env"]))
            return run or subprocess.CompletedProcess(argv, 0, '{"id":"r1","target":"card:1","reason":"broken","note":null}\n', "")

        with unittest.mock.patch.dict(os.environ, {"FEEDBACK_DB_URL": dsn or ""}), \
                unittest.mock.patch.object(sources.shutil, "which", return_value=psql), unittest.mock.patch.object(sources.subprocess, "run", side_effect=fake):
            return sources.fetch(SQL, Path("/")), calls

    def test_reads_rows_read_only_and_bounded_with_nothing_secret_in_argv(self) -> None:
        rows, calls = self.fetch()
        self.assertEqual([(r.id, r.target, r.reason, r.note) for r in rows], [("r1", "card:1", "broken", "")])
        (argv, env), = calls
        self.assertNotIn("s3cret", " ".join(argv))
        self.assertEqual((env["PGPASSWORD"], env["PGHOST"], env["PGPORT"], env["PGUSER"], env["PGSSLMODE"]), ("p@ss-s3cret", "db.example.test", "6543", "reader.ref", "require"))
        self.assertIn("default_transaction_read_only=on", env["PGOPTIONS"])
        self.assertIn("statement_timeout=", env["PGOPTIONS"])
        self.assertTrue(env["PGCONNECT_TIMEOUT"])
        self.assertNotIn("FEEDBACK_DB_URL", env)

    def test_refusals_name_the_fix_and_never_the_dsn(self) -> None:
        cases = [dict(dsn=None), dict(psql=None), dict(dsn="not a url s3cret"),
                 dict(run=subprocess.CompletedProcess([], 2, "", f"could not connect {DSN}"))]
        cases += [dict(dsn=f"postgres://{u}:s3cret@h/d") for u in ("postgres", "postgres.abcref", "supabase_admin", "service_role")]
        for case in cases:
            with self.assertRaises(sources.SourceError, msg=str(case)) as refused:
                self.fetch(**case)
            for secret in ("s3cret", "example.test", "reader.ref"):
                self.assertNotIn(secret, str(refused.exception))
        with self.assertRaisesRegex(sources.SourceError, "role with SELECT"):
            self.fetch(dsn="postgres://postgres:x@h/d")


if __name__ == "__main__":
    unittest.main()
