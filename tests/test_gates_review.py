"""Review gate: with review=require, gh pr create is denied unless the review record equals HEAD. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import gates  # noqa: E402

HERMETIC = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}


class ReviewGateValues(unittest.TestCase):
    def test_off_by_default_require_when_fleet_sets_it(self) -> None:
        self.assertEqual(gates.parse("")["review"], "off")
        self.assertIn("review=require", gates.encode({"gates": {"review": "require"}}))
        self.assertIn("review=off", gates.encode({}))

    def test_typo_tightens(self) -> None:
        self.assertEqual(gates.parse("review=of")["review"], "require")


class ReviewGate(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.data = tempfile.mkdtemp()
        for args in (["init", "-q"], ["-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "one"]):
            subprocess.run(["git", *args], cwd=self.dir, check=True)

    def run_script(self, script: str, *args: str, stdin: dict | None = None, gate: str = "review=require"):
        return subprocess.run([sys.executable, str(SCRIPTS / script), *args], cwd=self.dir, text=True, capture_output=True,
                              input=json.dumps(stdin) if stdin is not None else None,
                              env={**HERMETIC, "SDLC_DATA_DIR": self.data, "SDLC_GATES": gate})

    def pr_create(self, gate: str = "review=require") -> str:
        out = self.run_script("guard.py", stdin={"cwd": str(self.dir), "tool_input": {"command": "gh pr create --draft"}}, gate=gate)
        return json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] if out.stdout else "allow"

    def test_require_denies_without_a_review_record(self) -> None:
        self.assertEqual(self.pr_create(), "deny")

    def test_record_of_current_head_lets_the_pr_gate_ask(self) -> None:
        self.run_script("state.py", "reviewed")
        self.assertEqual(self.pr_create(), "ask")
        self.assertEqual(self.pr_create("review=require,pr=auto"), "allow")

    def test_new_commit_after_review_denies_again(self) -> None:
        self.run_script("state.py", "reviewed")
        subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "two"], cwd=self.dir, check=True)
        self.assertEqual(self.pr_create(), "deny")

    def test_off_ignores_the_record_and_merge_is_not_gated(self) -> None:
        self.assertEqual(self.pr_create("review=off"), "ask")
        out = self.run_script("guard.py", stdin={"cwd": str(self.dir), "tool_input": {"command": "gh pr merge 3"}})
        self.assertEqual(json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"], "ask")


if __name__ == "__main__":
    unittest.main()
