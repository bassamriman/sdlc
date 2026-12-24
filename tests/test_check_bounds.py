"""Every check ends, and green says what ran: step time limits, orphan cleanup, the slot line, the green line and its row.
Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
HERMETIC = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def gone(pid: int, seconds: float = 3) -> bool:
    """True once the process has left the table: a killed child is a zombie until its parent reaps it."""
    until = time.monotonic() + seconds
    while alive(pid) and time.monotonic() < until:
        time.sleep(0.05)
    return not alive(pid)


class Repo(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp()).resolve()
        self.data = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(shutil.rmtree, self.data, True)
        (self.data / "telemetry.on").touch()
        subprocess.run(["git", "init", "-q"], cwd=self.dir, check=True)
        (self.dir / ".sdlc").mkdir()

    def stack(self, **definition) -> None:
        (self.dir / ".sdlc" / "stack.json").write_text(json.dumps(definition))

    def env(self, **more: str) -> dict:
        return {**HERMETIC, "SDLC_DATA_DIR": str(self.data), **more}

    def check(self, **env: str):
        return subprocess.run([sys.executable, str(SCRIPTS / "check.py")], cwd=self.dir, text=True, capture_output=True,
                              check=False, env=self.env(**env), timeout=60)

    def rows(self) -> list[dict]:
        log = self.data / "usage.jsonl"
        rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return [r for r in rows if r["kind"] == "check"]


class StepsEnd(Repo):
    HUNG = "echo 'Found 1 errors.'; sleep 30 & echo $! > .sdlc/child; wait"

    def test_a_step_over_its_limit_is_red_shows_its_output_and_leaves_no_child(self) -> None:
        for limit in (1, {"test": 1}):
            self.stack(check=["test"], commands={"test": self.HUNG}, ratchet={"test": 5}, timeout_s=limit)
            began = time.monotonic()
            out = self.check()
            self.assertLess(time.monotonic() - began, 5, limit)
            self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
            self.assertIn("FAIL test", out.stdout)
            self.assertIn("Found 1 errors.", out.stdout, "what it had written")
            self.assertIn("timed out after 1s (timeout_s)", out.stdout)
            self.assertNotIn("GREEN", out.stdout)
            self.assertTrue(gone(int((self.dir / ".sdlc" / "child").read_text())))

    def test_a_limit_that_is_not_a_positive_number_stops_the_check(self) -> None:
        for value in ("soon", 0, -1, True, None, {"test": "soon"}):
            self.stack(check=["test"], commands={"test": "touch .sdlc/ran"}, timeout_s=value)
            out = self.check()
            self.assertEqual(out.returncode, 2, f"{value}: {out.stdout}{out.stderr}")
            self.assertIn("timeout_s", out.stdout)
            self.assertFalse((self.dir / ".sdlc" / "ran").exists())
            self.assertEqual(self.rows(), [])
            self.assertFalse((self.dir / ".sdlc" / "state.json").exists())


if __name__ == "__main__":
    unittest.main()
