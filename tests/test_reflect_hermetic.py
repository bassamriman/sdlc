"""The test helper must never be able to reach the developer's real telemetry dir. Python 3.9+."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_scripts as t  # noqa: E402

REAL = str(Path.home() / ".local/share/sdlc")


class HermeticHelperTests(unittest.TestCase):
    def test_helper_env_points_at_scratch_not_real(self) -> None:
        out = t.run("record.py", "status", cwd=t.ROOT).stdout
        self.assertIn(t.SCRATCH_DATA, out)
        self.assertNotIn(REAL, out)

    def test_hermetic_snapshot_drops_every_sdlc_var(self) -> None:
        self.assertFalse([k for k in t.HERMETIC if k.startswith("SDLC_")])


if __name__ == "__main__":
    unittest.main()
