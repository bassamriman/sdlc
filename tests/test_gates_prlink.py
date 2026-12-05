"""prlink.py records the PR URL for every PR-create form guard.py gates. Run: python3 -m unittest discover -s tests."""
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
HERMETIC = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}
URL = "https://github.com/o/r/pull/7"


class PrLink(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(shutil.rmtree, self.data, True)
        subprocess.run(["git", "init", "-q"], cwd=self.dir, check=True)

    def recorded(self, command: str) -> str | None:
        state = self.dir / ".sdlc" / "state.json"
        if state.exists():
            state.unlink()
        event = {"tool_name": "Bash", "tool_input": {"command": command}, "tool_response": {"stdout": URL + "\n"}}
        subprocess.run([sys.executable, str(SCRIPTS / "prlink.py")], cwd=self.dir, input=json.dumps(event), text=True,
                       capture_output=True, env={**HERMETIC, "SDLC_DATA_DIR": self.data})
        return json.loads(state.read_text()).get("pr_url") if state.exists() else None

    def test_every_create_form_is_recorded(self) -> None:
        for command in ("gh pr create --fill", "gh pr new", "gh -R o/r pr create", "gh --repo o/r pr new --draft", "env gh pr create",
                        "cd x && gh pr create"):
            self.assertEqual(self.recorded(command), URL, command)

    def test_other_commands_record_nothing(self) -> None:
        for command in ("gh pr view 7", "gh pr merge 7", "echo 'gh pr create'", "gh pr list"):
            self.assertIsNone(self.recorded(command), command)


if __name__ == "__main__":
    unittest.main()
