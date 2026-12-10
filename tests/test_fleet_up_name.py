"""fleet.py up --name <epic> names the epic. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_fleet_slices import ROOT, fleet


class UpName(unittest.TestCase):
    def test_epic_name_reads_the_flag_in_either_form_and_still_the_bare_word(self) -> None:
        cases = {("--name", "my-epic", "--run"): "my-epic", ("--run", "--name", "my-epic"): "my-epic",
                 ("--name=my-epic",): "my-epic", ("my-epic", "--run"): "my-epic", ("--run",): None}
        for args, want in cases.items():
            self.assertEqual(fleet.epic_name(list(args)), want, args)

    def test_up_dry_run_with_name_writes_the_named_fleet(self) -> None:
        cwd = Path(tempfile.mkdtemp()).resolve()
        env = {"PATH": "/usr/bin:/bin", "HOME": str(cwd)}
        subprocess.run([sys.executable, str(ROOT / "scripts" / "fleet.py"), "up", "--name", "my-epic"], cwd=cwd, env=env, capture_output=True, text=True)
        self.assertEqual(json.loads((cwd / "fleet.json").read_text())["name"], "my-epic")


if __name__ == "__main__":
    unittest.main()
