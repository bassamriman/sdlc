"""state.py status changes the Status line and PR url of .sdlc/context.md without a full /sdlc:save. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
HERMETIC = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}
CONTEXT = """# Saved context
**Status**: in-progress
**Branch**: b at abc1234   **Base**: origin/main   **PR**: none
**Uncommitted**: none
**Next**: /sdlc:red "Slice 2"
## Progress
- Done: slice 1
"""


class Status(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(shutil.rmtree, self.data, True)
        subprocess.run(["git", "init", "-q"], cwd=self.dir, check=True)
        (self.dir / ".sdlc").mkdir()
        self.context = self.dir / ".sdlc" / "context.md"

    def status(self, *args: str, env: dict | None = None):
        return subprocess.run([sys.executable, str(SCRIPTS / "state.py"), "status", *args], cwd=self.dir, capture_output=True, text=True,
                              env={**HERMETIC, "SDLC_DATA_DIR": self.data, **(env or {})})

    def test_only_the_status_line_changes(self) -> None:
        self.context.write_text(CONTEXT)
        self.assertEqual(self.status("blocked").returncode, 0)
        self.assertEqual(self.context.read_text(), CONTEXT.replace("**Status**: in-progress", "**Status**: blocked"))

    def test_the_pr_url_replaces_the_pr_field_on_the_branch_line(self) -> None:
        self.context.write_text(CONTEXT)
        self.status("pr-open", "--pr", "https://github.com/o/r/pull/3")
        text = self.context.read_text()
        self.assertIn("**Status**: pr-open", text)
        self.assertIn("**Base**: origin/main   **PR**: https://github.com/o/r/pull/3\n", text)

    def test_an_unknown_status_changes_nothing_and_fails(self) -> None:
        self.context.write_text(CONTEXT)
        out = self.status("finished")
        self.assertNotEqual(out.returncode, 0)
        self.assertEqual(self.context.read_text(), CONTEXT)

    def test_without_a_saved_context_a_minimal_one_is_written_that_the_fleet_can_read(self) -> None:
        self.assertEqual(self.status("blocked", "--pr", "none").returncode, 0)
        text = self.context.read_text()
        self.assertIn("**Status**: blocked", text)
        self.assertIn("**PR**: none", text)

    def test_prose_mentioning_status_is_not_rewritten_in_place_of_the_field(self) -> None:
        self.context.write_text("- note: **Status**: is the field below\n" + CONTEXT)
        self.status("done")
        self.assertIn("- note: **Status**: is the field below", self.context.read_text())
        self.assertIn("\n**Status**: done\n", self.context.read_text())

    def test_pr_flag_without_a_value_is_refused(self) -> None:
        self.context.write_text(CONTEXT)
        self.assertEqual(self.status("pr-open", "--pr").returncode, 2)
        self.assertEqual(self.context.read_text(), CONTEXT)

    def test_a_context_with_no_pr_field_gets_one(self) -> None:
        self.context.write_text("# Saved context\n**Status**: in-progress\n**Next**: x\n")
        self.status("pr-open", "--pr", "https://github.com/o/r/pull/3")
        self.assertIn("**PR**: https://github.com/o/r/pull/3", self.context.read_text())

    def test_a_fleet_agent_reports_the_new_status_to_the_orchestrator(self) -> None:
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import notify
        import state
        self.context.write_text(CONTEXT)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.dir)
        hermetic = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": self.data})  # in-process: nothing may reach the real log
        hermetic.start()
        self.addCleanup(hermetic.stop)
        with unittest.mock.patch.object(notify, "notify", return_value=True) as posted:
            state.main(["state.py", "status", "blocked"])
        posted.assert_called_once_with("status blocked; pr none")


class LaunchPrompt(unittest.TestCase):
    def test_the_launch_prompt_points_status_only_changes_at_the_script(self) -> None:
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import fleet
        root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, root, True)
        (root / ".sdlc").mkdir()
        spec = {"name": "epic", "base": "main", "agents": [{"name": "api", "repo": "git@github.com:o/api.git", "branch": "f"}]}
        (root / ".sdlc" / "fleet.json").write_text(json.dumps(spec))
        loaded = fleet.load_fleet(root)
        command = fleet.launch_command(root, loaded["agents"][0], loaded)
        self.assertIn(str(SCRIPTS / "state.py") + " status", command.replace("\\", ""))
        self.assertIn("/sdlc:save", command)


if __name__ == "__main__":
    unittest.main()
