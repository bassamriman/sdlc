"""hooktime.py bench times the commands a hooks.json starts, per event, so before and after can be compared. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


class Bench(unittest.TestCase):
    def bench(self, hooks: dict, *args: str):
        path = Path(tempfile.mkdtemp()) / "hooks.json"
        path.write_text(json.dumps({"hooks": hooks}))
        return subprocess.run([sys.executable, str(SCRIPTS / "hooktime.py"), "bench", str(path), "--runs", "3", *args], capture_output=True, text=True)

    def test_each_command_of_a_matching_entry_is_timed_and_summed_per_call(self) -> None:
        hooks = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"command": "true"}, {"command": "true"}]}, {"matcher": "Write", "hooks": [{"command": "true"}]}]}
        rows = json.loads(self.bench(hooks).stdout)
        bash = next(r for r in rows if r["event"] == "PreToolUse" and r["tool"] == "Bash")
        self.assertEqual(bash["processes"], 2)
        self.assertEqual(len(bash["commands"]), 2)
        self.assertGreaterEqual(bash["total_p95_ms"], bash["commands"][0]["p95_ms"])

    def test_a_failing_command_is_still_timed(self) -> None:
        rows = json.loads(self.bench({"UserPromptSubmit": [{"hooks": [{"command": "exit 2"}]}]}).stdout)
        self.assertEqual(rows[0]["processes"], 1)


if __name__ == "__main__":
    unittest.main()
