"""check.py on GREEN points at the commit record template; the generic pack lints with git diff --check.
Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERMETIC = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}


class CheckGreen(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(shutil.rmtree, self.data, True)
        subprocess.run(["git", "init", "-q"], cwd=self.dir, check=True)
        (self.dir / ".sdlc").mkdir()
        shutil.copy(ROOT / "stacks" / "generic.json", self.dir / ".sdlc" / "stack.json")

    def check(self):
        return subprocess.run([sys.executable, str(ROOT / "scripts" / "check.py")], cwd=self.dir, text=True, capture_output=True,
                              env={**HERMETIC, "SDLC_DATA_DIR": self.data})

    def test_generic_pack_lints_with_git_diff_check(self) -> None:
        self.assertEqual(json.loads((ROOT / "stacks" / "generic.json").read_text())["commands"]["lint"], "git diff --check && git diff --cached --check")

    def test_green_points_at_the_record_template(self) -> None:
        (self.dir / ".sdlc" / "stack.json").write_text(json.dumps({"check": ["test"], "commands": {"test": "true"}}))
        out = self.check()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("commit record template: ", out.stdout)
        self.assertTrue(Path(out.stdout.split("commit record template: ")[1].split()[0]).is_file())

    def test_empty_repo_goes_green_on_the_generic_pack(self) -> None:
        out = self.check()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("GREEN", out.stdout)

    def test_whitespace_error_goes_red(self) -> None:
        (self.dir / "a.txt").write_text("clean\n")
        subprocess.run(["git", "add", "a.txt"], cwd=self.dir, check=True)
        subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "-m", "a"], cwd=self.dir, check=True)
        (self.dir / "a.txt").write_text("trailing   \n")
        out = self.check()
        self.assertNotEqual(out.returncode, 0, out.stdout)
        self.assertNotIn("GREEN", out.stdout)
        subprocess.run(["git", "add", "a.txt"], cwd=self.dir, check=True)
        self.assertNotIn("GREEN", self.check().stdout, "a staged whitespace error is red too")

    def test_new_staged_file_in_an_empty_repo_goes_red(self) -> None:
        (self.dir / "b.txt").write_text("x \n")
        subprocess.run(["git", "add", "b.txt"], cwd=self.dir, check=True)
        self.assertNotIn("GREEN", self.check().stdout)


if __name__ == "__main__":
    unittest.main()
