"""Trust seen and fixed from a phone: the keys Claude Code looks up, listed and checked without writing. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import io
import json
import os
import shlex
import unittest
import unittest.mock
from contextlib import redirect_stderr
from pathlib import Path

# isort: off
import fleetpatch  # puts scripts/ on the path
from test_fleet_trust import Fleet
import fleet
import fleet_store
import guard
import isolate
import trust
# isort: on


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

    def test_the_orchestrator_is_covered_before_it_exists(self) -> None:
        self.init("api")
        self.quiet("trust", "--run")
        code, lines = self.lines()
        self.assertEqual(code, 0, lines)
        self.assertIn(f"trusted   {self.root / 'orchestrator'}", lines)

    def test_a_trusted_clone_mode_fleet_marks_a_new_store_too(self) -> None:
        self.init("api", workspace="clone")
        self.quiet("trust", "--run")
        other = self.home / "other"
        fleet_store.subprocess.run(["git", "clone", "-q", str(self.source), str(other)], check=True)
        spec = json.loads((self.root / ".sdlc" / "fleet.json").read_text())
        spec["agents"].append({"name": "web", "path": str(other), "branch": "web"})
        (self.root / "fleet.json").write_text(json.dumps(spec))
        fleet.init(self.root / "fleet.json")
        code, lines = self.lines()
        self.assertEqual(code, 0, lines)

    def test_check_with_run_writes_nothing_and_stays_gated(self) -> None:
        self.init("api")
        before = self.config.read_bytes()
        for flags in (("--check", "--run"), ("--run", "--check")):
            self.quiet("trust", *flags)
            command = "python3 /p/scripts/fleet.py trust " + " ".join(flags)
            self.assertEqual(guard.fleet_gate(command), "trust", command)
            self.assertTrue(isolate.grants_trust(command, os.getcwd()), command)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse(trust.marker(self.root).exists())


class Refused(Fleet):
    def store(self) -> str:
        return str(fleet_store.store_dir(self.root, {"path": str(self.source)}).resolve())

    def fix(self) -> str:
        return f"cd {shlex.quote(str(self.root))} && python3 "

    def test_launch_names_the_store_and_one_command(self) -> None:
        self.init("api")
        with fleetpatch.patch("session_flags", return_value=""):
            code, out = self.quiet("launch", "api", "--run")
        self.assertEqual(code, 3)
        for part in (f"not launched: {self.store()} is not a trusted folder", self.fix(), "fleet.py trust --run"):
            self.assertIn(part, out)
        self.assertNotIn("&& claude", out)

    def test_one_store_is_said_to_the_owner_once_and_reported_with_its_folder(self) -> None:
        self.init("api", "web")
        with fleetpatch.patch("tell_owner") as told, fleetpatch.patch("start_watch"), fleetpatch.patch("listed_sessions", return_value=[]), \
                redirect_stderr(io.StringIO()):
            first = fleet.orchestrate(self.root, run=True)
            again = fleet.orchestrate(self.root, run=True)
        self.assertEqual(first["untrusted"], {"api": self.store(), "web": self.store()})
        self.assertEqual(again["untrusted"], first["untrusted"])
        self.assertEqual(told.call_count, 1)
        self.assertIn(self.store(), told.call_args[0][1])
        self.assertIn("api, web", told.call_args[0][1])

    def test_with_the_trust_gate_off_the_command_is_for_that_folder(self) -> None:
        self.init("api", gates={"trust": "off"})
        with fleetpatch.patch("session_flags", return_value=""):
            out = self.quiet("launch", "api", "--run")[1]
        self.assertIn(f"cd {shlex.quote(self.store())} && claude", out)
        self.assertNotIn("trust --run", out)

class Documented(unittest.TestCase):
    def test_readme_and_fleet_reference_explain_the_store(self) -> None:
        root = Path(__file__).resolve().parent.parent
        for name in ("README.md", "skills/fleet/references/fleet.md"):
            text = (root / name).read_text()
            for part in ('sdlc-trust() { (cd "$1" && python3 <plugin>/scripts/fleet.py trust --run); }', ".sdlc/repos/", "trust --check",
                         "marking the agent folder is not enough"):
                self.assertIn(part, text, name)


if __name__ == "__main__":
    unittest.main()
