"""No test may reach the developer's real telemetry: HOME points at a scratch folder for the whole run, so a child process that
lost SDLC_DATA_DIR still writes nowhere real. Sorts first, so discovery imports it before any module copies the environment;
a module run on its own imports it by name. Python 3.9+."""
from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
REAL_HOME = os.environ.get("HOME", "")
SANDBOX = tempfile.mkdtemp(prefix="sdlc-test-home-")
os.environ["HOME"] = SANDBOX
atexit.register(shutil.rmtree, SANDBOX, True)
# nor the real claude CLI: whatever a test forgets to patch reaches a stub that fails
STUBS = Path(SANDBOX) / "stubs"
STUBS.mkdir()
(STUBS / "claude").write_text("#!/bin/sh\nexit 1\n")
(STUBS / "claude").chmod(0o755)
os.environ["PATH"] = f"{STUBS}{os.pathsep}{os.environ.get('PATH', '')}"


class Hermetic(unittest.TestCase):
    def test_a_child_that_lost_the_data_dir_still_cannot_reach_the_real_one(self) -> None:
        bare = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}
        out = subprocess.run([sys.executable, str(SCRIPTS / "record.py"), "status"], capture_output=True, text=True, env=bare, check=False).stdout
        self.assertIn(SANDBOX, out)
        self.assertNotIn(str(Path(REAL_HOME) / ".local/share/sdlc"), out)


if __name__ == "__main__":
    unittest.main()
