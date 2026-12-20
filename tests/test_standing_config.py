"""The "standing" array of fleet.json. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fleet_standing_config as config  # noqa: E402


def fleet(**over) -> dict:
    entry = {"name": "watch", "repo": "/r", "source": {"type": "jsonl", "path": "/f.jsonl"}, **over}
    return {"name": "e", "agents": [{"name": "api"}], "standing": [entry]}


class Parse(unittest.TestCase):
    def test_defaults_are_strict(self) -> None:
        (one,), errors = config.parse(fleet())
        self.assertEqual(errors, [])
        self.assertEqual((one.merge, one.review, one.poll_seconds, one.batch, one.limits.items_per_day, one.fix), ("ask", True, 300, 10, 20, ()))
        self.assertEqual(one.source, config.Jsonl("/f.jsonl"))

    def test_every_field_is_read(self) -> None:
        (one,), _ = config.parse(fleet(gates={"merge": "auto"}, poll_seconds=60, batch=3, rubric="small first", fix=["broken"], write_back="res.json",
                                       model="opus", limits={"workers": 2, "open_prs": 4, "items_per_day": 5, "usd_per_day": 1.5}))
        self.assertEqual((one.merge, one.model, one.fix, one.write_back), ("auto", "opus", ("broken",), "res.json"))
        self.assertEqual((one.limits.workers, one.limits.open_prs, one.limits.items_per_day, one.limits.usd_per_day), (2, 4, 5, 1.5))

    def test_a_misspelled_gate_or_review_tightens(self) -> None:
        (one,), _ = config.parse(fleet(gates={"merge": "Auto"}, review="off"))
        self.assertEqual((one.merge, one.review), ("ask", True))

    def test_supabase_source_names_an_env_var_and_one_select(self) -> None:
        (one,), errors = config.parse(fleet(source={"type": "supabase-sql", "query": "select 1 as id;"}))
        self.assertEqual((errors, one.source), ([], config.SupabaseSql("FEEDBACK_DB_URL", "select 1 as id")))

    def test_bad_entries_are_refused_and_never_echo_the_source(self) -> None:
        bad = [fleet(name="api"), fleet(name="orchestrator"), fleet(name="a/b"), fleet(repo=""), fleet(batch=0), fleet(source={"type": "x"}),
               fleet(source={"type": "supabase-sql", "dsn_env": "postgres://u:s3cret@h/d", "query": "select 1"}),
               fleet(source={"type": "supabase-sql", "query": "select 1; drop table s3cret"}),
               fleet(source={"type": "supabase-sql", "query": "with s3cret as (delete from t) select 1"})]
        for spec in bad:
            found, errors = config.parse(spec)
            self.assertEqual((found, len(errors)), ([], 1), spec)
            self.assertNotIn("s3cret", errors[0])

    def test_duplicate_names_keep_the_first(self) -> None:
        spec = fleet()
        spec["standing"] *= 2
        found, errors = config.parse(spec)
        self.assertEqual((len(found), len(errors)), (1, 1))


if __name__ == "__main__":
    unittest.main()
