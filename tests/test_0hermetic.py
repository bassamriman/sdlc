"""No test may reach the developer's real telemetry: HOME points at a scratch folder for the whole run, so a child process that
lost SDLC_DATA_DIR still writes nowhere real. Sorts first, so discovery imports it before any module copies the environment;
a module run on its own imports it by name. Python 3.9+."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import caller
import test_leftovers

test_leftovers.claim()  # before anything below, or any later module, makes a temporary folder
# a run started inside a fleet session must not act as that session: hooks and the bus write wherever these point
for name in ("SDLC_FLEET_ROOT", "SDLC_AGENT_NAME", "SDLC_AGENT_WORKSPACE"):
    os.environ.pop(name, None)
REAL_HOME = os.environ.get("HOME", "")
SANDBOX = tempfile.mkdtemp(prefix="sdlc-test-home-")
os.environ["HOME"] = SANDBOX
# nor the real claude CLI: whatever a test forgets to patch reaches a stub that fails
STUBS = Path(SANDBOX) / "stubs"
STUBS.mkdir()
(STUBS / "claude").write_text("#!/bin/sh\nexit 1\n")
(STUBS / "claude").chmod(0o755)
os.environ["PATH"] = f"{STUBS}{os.pathsep}{os.environ.get('PATH', '')}"
# speed only. No test is about background maintenance, and a commit otherwise starts one more process
os.environ.update({"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "maintenance.auto", "GIT_CONFIG_VALUE_0": "false",
                   "GIT_CONFIG_KEY_1": "gc.auto", "GIT_CONFIG_VALUE_1": "0"})
# on macOS /usr/bin/git is a launcher that looks the real git up on every call, which doubles each git command
if shutil.which("git") == "/usr/bin/git" and Path("/usr/bin/xcrun").exists():
    found = subprocess.run(["/usr/bin/xcrun", "-f", "git"], capture_output=True, text=True, check=False).stdout.strip()
    if found and Path(found).exists():
        (STUBS / "git").symlink_to(found)


# nor a look at the real processes and sessions: a test is the owner at a terminal, unless it says otherwise
caller.look = lambda: caller.Look([caller.Process(2, 1, "-zsh")], True, list)


class Hermetic(unittest.TestCase):
    def test_a_child_that_lost_the_data_dir_still_cannot_reach_the_real_one(self) -> None:
        bare = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}
        out = subprocess.run([sys.executable, str(SCRIPTS / "record.py"), "status"], capture_output=True, text=True, env=bare, check=False).stdout
        self.assertIn(SANDBOX, out)
        self.assertNotIn(str(Path(REAL_HOME) / ".local/share/sdlc"), out)


    def test_a_run_started_inside_an_agents_session_writes_nothing_into_its_fleet(self) -> None:
        fleet = Path(tempfile.mkdtemp())
        (fleet / ".sdlc").mkdir()
        (fleet / ".sdlc" / "fleet.json").write_text('{"name": "e", "agents": [{"name": "api"}]}')
        inside = {**os.environ, "SDLC_FLEET_ROOT": str(fleet), "SDLC_AGENT_NAME": "api", "SDLC_AGENT_WORKSPACE": str(fleet / "api")}
        death = ('{"hook_event_name": "StopFailure", "error": "rate_limit", '
                 '"session_id": "cccccccc-1111-2222-3333-444444444444"}')
        script = f"import json, test_0hermetic, record; record.from_event(json.loads({death!r}))"
        subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).parent, env=inside, check=True, timeout=60,
                       capture_output=True)
        self.assertEqual(sorted(p.name for p in fleet.iterdir()), [".sdlc"])


if __name__ == "__main__":
    unittest.main()
