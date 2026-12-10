"""Trusted merges: what an unattended fleet may merge. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import gates  # noqa: E402

HERMETIC = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}


class AutopilotRequiresReview(unittest.TestCase):
    def test_autopilot_sets_review_require(self) -> None:
        self.assertIn("review=require", gates.encode({"autopilot": True}))

    def test_epic_can_set_review_otherwise(self) -> None:
        self.assertIn("review=off", gates.encode({"autopilot": True, "gates": {"review": "off"}}))

    def test_without_autopilot_review_stays_off(self) -> None:
        self.assertIn("review=off", gates.encode({}))


class Repo(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(shutil.rmtree, self.data, True)
        self.git("init", "-q")
        self.git("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "one")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.dir, check=True, capture_output=True, text=True).stdout.strip()

    def run_script(self, script: str, *args: str, stdin: dict | None = None, gate: str = "review=require", env: dict | None = None):
        return subprocess.run([sys.executable, str(SCRIPTS / script), *args], cwd=self.dir, text=True, capture_output=True,
                              input=json.dumps(stdin) if stdin is not None else None,
                              env={**HERMETIC, "SDLC_DATA_DIR": self.data, "SDLC_GATES": gate, **(env or {})})

    def state(self) -> dict:
        try:
            return json.loads((self.dir / ".sdlc" / "state.json").read_text())
        except OSError:
            return {}

    def guard(self, command: str) -> str:
        out = self.run_script("guard.py", stdin={"cwd": str(self.dir), "tool_input": {"command": command}})
        return json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] if out.stdout else "allow"

    def reviewer_stops(self, agent: str = "sdlc:reviewer") -> None:
        self.run_script("reviewrec.py", stdin={"cwd": str(self.dir), "agent_type": agent, "hook_event_name": "SubagentStop"})


class ReviewRecordWrittenByTheReviewerHook(Repo):
    def test_reviewer_stop_records_head_and_tree(self) -> None:
        self.reviewer_stops()
        self.assertEqual(self.state()["reviewed_head"], self.git("rev-parse", "HEAD"))
        self.assertIn("reviewed_tree", self.state())

    def test_other_agents_record_nothing(self) -> None:
        self.reviewer_stops("Explore")
        self.assertNotIn("reviewed_head", self.state())

    def test_edit_after_review_unbinds_the_record(self) -> None:
        self.reviewer_stops()
        self.assertEqual(self.guard("gh pr create"), "ask")
        (self.dir / "late.py").write_text("x = 1\n")
        self.assertEqual(self.guard("gh pr create"), "deny")


class RecordsAreNotWritableByTheAgent(Repo):
    def test_state_cli_refuses_the_records(self) -> None:
        for args in (("reviewed",), ("mark-checked",), ("set", "checked_hash", "x"), ("set", "reviewed_head", "x"), ("set", "reviewed_tree", "x")):
            self.run_script("state.py", *args)
        self.assertEqual({k for k in self.state() if k.startswith(("checked", "reviewed"))}, set())

    def test_guard_denies_commands_that_name_a_record(self) -> None:
        for command in ('python3 state.py set reviewed_head abc', "echo '{\"checked_hash\": 1}' > .sdlc/state.json",
                        "sed -i s/a/b/ .sdlc/state.json", "python3 -c \"import json; json.dump({'reviewed_tree': 1}, open('.sdlc/state.json','w'))\""):
            self.assertEqual(self.guard(command), "deny", command)

    def test_reading_state_is_allowed(self) -> None:
        self.assertEqual(self.guard("cat .sdlc/state.json"), "allow")

    def test_check_records_the_green_tree(self) -> None:
        (self.dir / ".sdlc").mkdir()
        (self.dir / ".sdlc" / "stack.json").write_text(json.dumps({"commands": {"test": "true"}, "check": ["test"]}))
        self.run_script("check.py")
        self.assertIn("checked_hash", self.state())

    def test_state_json_is_a_protected_file_for_edit_tools(self) -> None:
        target = self.dir / ".sdlc" / "state.json"
        out = self.run_script("isolate.py", stdin={"tool_name": "Write", "tool_input": {"file_path": str(target)}}, env={"SDLC_AGENT_WORKSPACE": str(self.dir)})
        self.assertEqual(out.returncode, 2)


if __name__ == "__main__":
    unittest.main()
