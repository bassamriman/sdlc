"""Sessions stay alive and visible. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from test_fleet_slices import clone_dir, fleet, make_root
import bus  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def setUpModule() -> None:
    """Rows written by wakes and hooks go to a scratch folder, never the developer's log."""
    scratch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()})
    scratch.start()
    unittest.addModuleCleanup(scratch.stop)


class StopDelivers(unittest.TestCase):
    def stop(self, root: Path, who: str) -> str:
        env = {**os.environ, "SDLC_FLEET_ROOT": str(root), "SDLC_AGENT_NAME": who, "SDLC_AGENT_WORKSPACE": str(root / who)}
        return subprocess.run([sys.executable, str(SCRIPTS / "stopgate.py")], input="{}", capture_output=True, text=True, env=env).stdout

    def test_unread_messages_block_the_end_of_a_turn_once_and_are_shown(self) -> None:
        for who, sender in (("api", "orchestrator"), ("orchestrator", "api")):
            root = make_root()
            (root / who).mkdir(exist_ok=True)
            bus.send((root, sender), who, "read me")
            first = json.loads(self.stop(root, who))
            self.assertEqual(first["decision"], "block", who)
            self.assertIn("read me", first["reason"])
            self.assertEqual(self.stop(root, who), "", "read now, so the turn may end")

    def test_a_done_or_paused_agent_still_gets_its_messages(self) -> None:
        root = make_root()
        (clone_dir(root) / "context.md").write_text("**Status**: done\n")
        fleet._store(fleet.held_file(root), ["api"])
        bus.send((root, "orchestrator"), "api", "you are paused")
        self.assertIn("you are paused", self.stop(root, "api"))


if __name__ == "__main__":
    unittest.main()
