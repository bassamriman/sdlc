"""One check per repo: a declared step that cannot start is red, red-on-base steps are ratcheted, sdlc.check.json is the
definition and the green record is bound to it. Run: python3 -m unittest discover -s tests."""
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


def findings(n: int) -> str:
    return f"echo 'Found {n} errors.'; exit 1"


class Repo(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp()).resolve()
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(shutil.rmtree, self.data, True)
        subprocess.run(["git", "init", "-q"], cwd=self.dir, check=True)
        (self.dir / ".sdlc").mkdir()

    def stack(self, **definition) -> None:
        (self.dir / ".sdlc" / "stack.json").write_text(json.dumps(definition))

    def check(self):
        return subprocess.run([sys.executable, str(SCRIPTS / "check.py")], cwd=self.dir, text=True, capture_output=True,
                              env={**HERMETIC, "SDLC_DATA_DIR": self.data})

    def lint(self, command: str, **more):
        self.stack(check=["lint"], commands={"lint": command}, **more)
        return self.check()


class Steps(Repo):
    def test_a_declared_lint_tool_that_cannot_start_is_red(self) -> None:
        out = self.lint("no-such-tool-xyz check .")
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("MISSING lint", out.stdout)
        self.assertNotIn("GREEN", out.stdout)

    def test_a_ratcheted_step_passes_while_the_count_does_not_grow(self) -> None:
        for count in (3, 2):
            out = self.lint(findings(count), ratchet={"lint": 3})
            self.assertEqual(out.returncode, 0, out.stdout)
            self.assertIn(f"RATCHET lint: {count} of at most 3", out.stdout)

    def test_a_ratcheted_step_is_red_when_the_count_grows(self) -> None:
        out = self.lint(findings(4), ratchet={"lint": 3})
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("4", out.stdout)

    def test_a_ratcheted_step_with_no_readable_count_is_red(self) -> None:
        self.assertEqual(self.lint("echo crashed; exit 1", ratchet={"lint": 3}).returncode, 1)

    def test_a_ratcheted_step_that_cannot_start_is_red(self) -> None:
        self.assertEqual(self.lint("echo 'Found 1 errors.'; no-such-tool-xyz", ratchet={"lint": 3}).returncode, 1)

    def test_a_step_can_declare_how_its_count_is_read(self) -> None:
        self.assertEqual(self.lint("echo 'bad: 2'; exit 1", ratchet={"lint": 2}, count={"lint": r"bad: (\d+)"}).returncode, 0)


class Definition(Repo):
    def define(self, **definition) -> None:
        (self.dir / "sdlc.check.json").write_text(json.dumps(definition))

    def test_the_tracked_definition_replaces_the_stack_file(self) -> None:
        self.stack(check=["test"], commands={"test": "true"})
        self.define(check=["test"], commands={"test": "exit 1"})
        out = self.check()
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("FAIL test: exit 1", out.stdout)

    def test_a_definition_needs_no_stack_file(self) -> None:
        self.define(check=["test"], commands={"test": "true"})
        self.assertEqual(self.check().returncode, 0)

    def test_a_declared_step_without_a_command_is_red(self) -> None:
        self.define(check=["test", "lint"], commands={"test": "true"})
        out = self.check()
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("MISSING lint", out.stdout)

    def test_a_malformed_definition_stops_the_gate(self) -> None:
        self.stack(check=["test"], commands={"test": "true"})
        for body in ("{", "[]", '{"check": "test"}'):
            (self.dir / "sdlc.check.json").write_text(body)
            out = self.check()
            self.assertEqual(out.returncode, 2, body + out.stdout + out.stderr)
            self.assertIn("sdlc.check.json", out.stdout)


if __name__ == "__main__":
    unittest.main()
