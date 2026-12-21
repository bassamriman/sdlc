"""Trust seen and fixed from a phone: the keys Claude Code looks up, listed and checked without writing. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import unittest
import unittest.mock

import fleet_store
import guard
import isolate
import trust
from test_fleet_trust import Fleet


class Check(Fleet):
    def store(self) -> str:
        return str(fleet_store.store_dir(self.root, {"path": str(self.source)}).resolve())

    def lines(self) -> tuple[int, list[str]]:
        code, out = self.quiet("trust", "--check")
        return code, out.strip().splitlines()

    def test_a_linked_worktree_is_checked_by_its_store(self) -> None:
        self.init("api", "web")
        code, lines = self.lines()
        stores = [line for line in lines if self.store() in line]
        self.assertEqual((code, len(stores)), (1, 1))  # one store, one line, whatever the number of agents
        self.assertTrue(stores[0].startswith("untrusted"))
        self.assertIn("api", stores[0])
        self.assertIn("web", stores[0])

    def test_marking_the_agent_folder_does_not_count(self) -> None:
        self.init("api")
        self.config.write_text(json.dumps({"projects": {str(self.root / "api" / "source"): {"hasTrustDialogAccepted": True}}}))
        code, lines = self.lines()
        self.assertEqual(code, 1)
        self.assertTrue(next(line for line in lines if self.store() in line).startswith("untrusted"))

    def test_all_trusted_exits_zero_and_writes_nothing(self) -> None:
        self.init("api")
        trust.mark(trust.fleet_folders(self.root, json.loads((self.root / ".sdlc" / "fleet.json").read_text())))
        before = (self.config.read_bytes(), self.config.stat().st_mtime_ns)
        with unittest.mock.patch.dict(os.environ, {"SDLC_AGENT_WORKSPACE": str(self.root / "api")}):
            code, lines = self.lines()
        self.assertEqual(code, 0, lines)
        self.assertTrue(all(line.startswith("trusted") for line in lines), lines)
        self.assertEqual((self.config.read_bytes(), self.config.stat().st_mtime_ns), before)
        self.assertFalse(trust.marker(self.root).exists())

    def test_a_store_without_a_working_copy_is_listed(self) -> None:
        self.init("api")
        spare = self.root / ".sdlc" / "repos" / "spare-00000000"
        fleet_store.subprocess.run(["git", "clone", "-q", "--no-checkout", str(self.source), str(spare)], check=True)
        self.assertIn(str(spare.resolve()), "\n".join(self.lines()[1]))
        listed = json.loads(self.quiet("trust")[1])["would_trust"]
        self.assertIn(str(spare.resolve()), listed)
        self.assertIn(self.store(), listed)
        self.assertNotIn(str(self.root / "api" / "source"), listed)

    def test_an_unreadable_trust_file_is_said_not_guessed(self) -> None:
        self.init("api")
        self.config.write_text("{broken")
        code, lines = self.lines()
        self.assertEqual(code, 2)
        self.assertIn("could not be read", lines[0])
        self.assertEqual(self.config.read_text(), "{broken")

    def test_hooks_let_any_session_check(self) -> None:
        command = "python3 /p/scripts/fleet.py trust --check"
        self.assertIsNone(guard.fleet_gate(command))
        self.assertFalse(isolate.grants_trust(command, os.getcwd()))


if __name__ == "__main__":
    unittest.main()
