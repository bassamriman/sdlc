"""The plugin's own saves prompt nobody: allow rules and one-field updates. Run: python3 -m unittest discover -s tests."""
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
import fleet_launch  # noqa: E402


class Saves(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.repo = self.root / "a" / "repo"
        self.repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)

    def test_clone_settings_allow_reading_and_editing_own_folder_and_saved_state(self) -> None:
        fleet_launch.write_settings(self.root, {"name": "a", "path": str(self.repo)}, {"name": "e", "agents": []})
        allow = json.loads((self.repo / ".claude" / "settings.local.json").read_text())["permissions"]["allow"]
        folder = f"/{self.root / 'a'}/**"
        for rule in (f"Read({folder})", f"Edit({folder})", "Read(.sdlc/**)", "Edit(.sdlc/**)"):
            self.assertIn(rule, allow)

    def context(self, *args: str, text: str = "") -> int:
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}, "SDLC_DATA_DIR": str(self.root / "data")}
        return subprocess.run([sys.executable, str(SCRIPTS / "state.py"), "context", *args], cwd=self.repo, env=env, input=text,
                              capture_output=True, text=True).returncode

    def saved(self) -> str:
        return (self.repo / ".sdlc" / "context.md").read_text()

    def test_each_field_is_set_alone(self) -> None:
        self.assertEqual(self.context("set", "branch", "topic at abc"), 0)
        self.context("set", "base", "origin/main")
        self.context("set", "next", "/sdlc:red", "slice 2")
        self.context("set", "status", "blocked")
        self.context("set", "decisions", "-", text="- one\n- two\n")
        self.context("set", "decisions", "- three")
        self.context("set", "branch", "topic at def")
        text = self.saved()
        for line in ("**Status**: blocked", "**Branch**: topic at def", "**Base**: origin/main", "**Next**: /sdlc:red slice 2", "## Decisions\n- three\n"):
            self.assertIn(line, text)
        self.assertNotIn("- two", text)
        self.assertEqual(text.count("**Branch**"), 1)

    def test_a_field_sharing_a_line_leaves_its_neighbours(self) -> None:
        (self.repo / ".sdlc").mkdir()
        (self.repo / ".sdlc" / "context.md").write_text("# Saved context\n**Branch**: a at 1   **Base**: m   **PR**: none\n")
        self.context("set", "branch", "b at 2")
        self.assertIn("**Branch**: b at 2   **Base**: m   **PR**: none", self.saved())

    def test_unknown_field_or_bad_status_writes_nothing(self) -> None:
        for args in (("set", "colour", "red"), ("set", "status", "finished"), ("set", "next"), ("get", "next")):
            self.assertEqual(self.context(*args), 2, args)
        self.assertFalse((self.repo / ".sdlc" / "context.md").exists())


if __name__ == "__main__":
    unittest.main()
