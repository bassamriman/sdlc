"""reflect.py: corrupt lines, unused skills, uncut skill counts. Python 3.9+."""
from __future__ import annotations

import json
import shutil
import tempfile
import sys
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import reflect  # noqa: E402


def skill(name: str, ts: str = "2026-12-01T00:00:00+00:00") -> dict:
    return {"kind": "skill", "skill": name, "ts": ts}


class ReflectTests(unittest.TestCase):
    def test_reflect_skips_corrupt_line(self) -> None:
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        (d / "usage.jsonl").write_text(json.dumps(skill("sdlc:plan")) + "\n{not json\n[1]\n{\"x\": 1}\n" + json.dumps(skill("sdlc:red")) + "\n")
        with unittest.mock.patch.object(reflect.record, "data_dir", return_value=d):
            self.assertEqual([r["skill"] for r in reflect.read("usage")], ["sdlc:plan", "sdlc:red"])

    def test_reflect_unused(self) -> None:
        with unittest.mock.patch.object(reflect, "skill_dirs", return_value=["plan", "red", "par"]):
            out = reflect.summary([skill("sdlc:plan"), skill("red")], [])
        self.assertEqual(out["unused"], ["par"])

    def test_reflect_full_skill_counts(self) -> None:
        rows = [skill(f"sdlc:s{i}") for i in range(30)]
        self.assertEqual(len(reflect.summary(rows, [])["skills"]), 30)


if __name__ == "__main__":
    unittest.main()
