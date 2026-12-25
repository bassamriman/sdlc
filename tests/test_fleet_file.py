"""A mistake in fleet.json is refused at once and by name. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import unittest
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import ClassVar

import fleetpatch  # noqa: F401  (puts scripts/ on the path)
import fleet
import fleet_file
import fleet_state
import fleet_status
import fleet_wakes
import gates
import notify


def agent(name: str, **extra) -> dict:
    return {"name": name, "repo": "/nonexistent/o/app.git", "branch": name, **extra}


class Root(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.root, True)
        patched = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": str(self.root / "data")})
        patched.start()
        self.addCleanup(patched.stop)

    def write(self, spec, folder: Path | None = None) -> Path:
        file = (folder or self.root) / "fleet.json"
        file.parent.mkdir(exist_ok=True)
        file.write_text(spec if isinstance(spec, str) else json.dumps(spec))
        return file

    def refused(self, spec) -> list[str]:
        self.write(spec, self.root / ".sdlc")
        with self.assertRaises(SystemExit) as stopped, redirect_stderr(io.StringIO()):
            fleet.load_fleet(self.root)
        return str(stopped.exception).splitlines()

    def says(self, spec: dict, *words: str) -> None:
        lines = self.refused(spec)
        self.assertTrue(any(all(w in line for w in words) for line in lines), f"{words} not in {lines}")


class Refusals(Root):
    def test_each_mistake_is_one_line_naming_agent_key_and_value(self) -> None:
        for spec, words in (
            ({"agents": [agent("a", depends=[{"on": "ghost"}])]}, ("agent a", "depends", "ghost")),
            ({"agents": [agent("a"), agent("a", branch="b")]}, ("agent a", "name")),
            ({"agents": [agent("a"), agent("b", repo="/nonexistent/o/app", branch="a")]}, ("agent b", "branch", "'a'")),
            ({"agents": [agent("a"), agent("b", depends=[{"on": "a", "phase": "later"}])]}, ("agent b", "phase", "later")),
            ({"agents": [agent("a", permission_mode="root")]}, ("agent a", "permission_mode", "root")),
            ({"permission_mode": "yolo", "agents": []}, ("permission_mode", "yolo")),
            ({"gates": {"pussh": "ask"}, "agents": []}, ("gates", "pussh")),
            ({"gates": {"push": "yes"}, "agents": []}, ("gates.push", "yes")),
            ({"gates": {"commit": "check,push=auto"}, "agents": []}, ("gates.commit", "check,push=auto")),
            ({"gates": "stric", "agents": []}, ("gates", "stric")),
            ({"merge_by": "me", "agents": []}, ("merge_by", "me")),
            ({"workspace": "copy", "agents": []}, ("workspace", "copy")),
            ({"agents": {"a": {}}}, ("agents",)),
            ({"agents": ["a"]}, ("agents[0]",)),
            ({"agents": [agent("a", branch=3)]}, ("agent a", "branch", "3")),
            ({"agents": [agent("a", depends="b")]}, ("agent a", "depends", "'b'")),
            ({"env": ["X=1"], "agents": []}, ("env",)),
            ({"autopilot": "yes", "agents": []}, ("autopilot", "yes")),
            ({"check_slots": 0, "agents": []}, ("check_slots", "0")),
            ({"limits": {"free_gb": -1}, "agents": []}, ("limits.free_gb", "-1")),
            ({"limits": {"disk_gb": "30"}, "agents": []}, ("limits.disk_gb", "30")),
            ({"stuck_seconds": True, "agents": []}, ("stuck_seconds", "True")),
            ({"agnts": []}, ("agents", "missing")),
            ({"agents": [agent("a", repo="/x\u0000y")]}, ("agent a", "repo")),
        ):
            with self.subTest(spec=spec):
                self.says({"name": "e", **spec}, *words)

    def test_every_mistake_is_listed_at_once(self) -> None:
        self.assertEqual(len(self.refused({"name": "e", "check_slots": -1, "agents": [agent("a", depends=[{"on": "x"}])]})), 2)

    def test_a_circle_that_can_never_move_is_named(self) -> None:
        both = [agent("a", depends=[{"on": "b"}]), agent("b", depends=[{"on": "a"}])]
        self.says({"name": "e", "agents": both}, "circle", "a -> b -> a")
        landing = [agent("a", depends=[{"on": "b", "phase": "merge"}]), agent("b", depends=[{"on": "a", "phase": "merge"}])]
        self.says({"name": "e", "agents": landing}, "circle")
        self.says({"name": "e", "agents": [agent("a", depends=[{"on": "a"}])]}, "circle", "a -> a")

    def test_building_on_one_that_lands_after_is_not_a_circle(self) -> None:
        agents = [agent("a", depends=[{"on": "b"}]), agent("b", depends=[{"on": "a", "phase": "merge"}])]
        self.write({"name": "e", "agents": agents}, self.root / ".sdlc")
        self.assertEqual(len(fleet.load_fleet(self.root)["agents"]), 2)

    def test_an_unknown_key_warns_and_is_kept(self) -> None:
        self.write({"name": "e", "colour": "red", "agents": [agent("a", mood="x")]}, self.root / ".sdlc")
        heard = io.StringIO()
        with redirect_stderr(heard):
            self.assertEqual(fleet.load_fleet(self.root)["colour"], "red")
        self.assertIn("colour", heard.getvalue())
        self.assertIn("mood", heard.getvalue())

    def test_a_mode_the_fleet_never_passes_through_warns_and_is_not_refused(self) -> None:
        self.write({"name": "e", "agents": [agent("a", permission_mode="bypassPermissions")]}, self.root / ".sdlc")
        heard = io.StringIO()
        with redirect_stderr(heard):
            fleet.load_fleet(self.root)
        self.assertIn("never used", heard.getvalue())

    def test_a_file_that_is_not_json_is_refused_by_line(self) -> None:
        self.assertIn("line 1", "\n".join(self.refused("{nope")))

    def test_the_documented_file_and_every_documented_setting_pass(self) -> None:
        spec = {"name": "e", "base": "main", "model": "sonnet", "effort": "medium", "gates": "strict", "merge_by": "agent",
                "autopilot": True, "env": {"N": 2}, "resources": ["docs"], "workspace": "clone", "deps": False,
                "limits": {"free_gb": None, "disk_gb": None}, "check_slots": 2, "clean": ["node_modules"], "plugin_dir": "/p",
                "unread_restart_seconds": 0, "restart_cooldown_seconds": 900, "stuck_seconds": 600, "step_wait_seconds": 0,
                "standing": [], "agents": [agent("a", brief="x", model="opus", effort="high", permission_mode="plan")]}
        self.write(spec, self.root / ".sdlc")
        heard = io.StringIO()
        with redirect_stderr(heard):
            fleet.load_fleet(self.root)
        self.assertEqual(heard.getvalue(), "")


class AllOrNothing(Root):
    good: ClassVar = {"name": "e", "agents": [], "gates": {"wake": "ask", "launch": "ask"}}

    def test_a_bad_new_file_leaves_the_old_one_and_clones_nothing(self) -> None:
        fleet.init(self.write(self.good))
        kept = (self.root / ".sdlc" / "fleet.json").read_text()
        new = self.write({"name": "e", "agents": [agent("a"), agent("a")]}, self.root / "draft")
        with self.assertRaises(SystemExit):
            fleet.init(new, self.root)
        self.assertEqual((self.root / ".sdlc" / "fleet.json").read_text(), kept)
        self.assertFalse((self.root / "a").exists())
        self.assertEqual(list((self.root / ".sdlc").glob("fleet.*.json")), [])

    def test_an_agent_with_no_source_or_branch_is_refused_before_anything_is_made(self) -> None:
        for bad, word in (({"name": "a", "branch": "x"}, "repo"), ({"name": "a", "repo": "r"}, "branch")):
            with self.assertRaises(SystemExit) as stopped:
                fleet.init(self.write({"name": "e", "agents": [bad]}))
            self.assertIn(word, str(stopped.exception))
            self.assertFalse((self.root / ".sdlc").exists())

    def test_a_file_that_turns_bad_never_reads_as_no_gate(self) -> None:
        fleet.init(self.write(self.good))
        for bad in ("{half", json.dumps({**self.good, "gates": {"wake": "nope"}})):
            (self.root / ".sdlc" / "fleet.json").write_text(bad)
            with self.assertRaises(SystemExit):
                fleet_wakes.gated(self.root, "wake")

    def test_the_watcher_survives_a_refused_file(self) -> None:
        self.write("{half", self.root / ".sdlc")
        with self.assertRaises(fleet_file.BadFleet) as stopped:
            fleet.load_fleet(self.root)
        self.assertIsInstance(stopped.exception, Exception, "its loop catches Exception, not SystemExit")

    def test_sync_and_resume_refuse_the_same_file(self) -> None:
        self.write({"name": "e", "agents": [agent("a", depends=[{"on": "x"}])]}, self.root / ".sdlc")
        held = self.root / "orchestrator" / "held.json"
        held.parent.mkdir()
        held.write_text('["a"]')
        for argv in (["sync"], ["resume", "a"]):
            with unittest.mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": str(self.root)}), redirect_stdout(io.StringIO()), \
                    self.assertRaises(SystemExit) as stopped:
                fleet.main(argv)
            self.assertIn("'x'", str(stopped.exception))
        self.assertEqual(held.read_text(), '["a"]')


class StatusWords(Root):
    forms = (
        ("blocked - waiting for the schema", "blocked", "waiting for the schema"),
        ("blocked: waiting", "blocked", "waiting"),
        ("blocked (no credentials)", "blocked", "no credentials"),
        ("Blocked", "blocked", ""),
        ("**blocked** — the owner must decide", "blocked", "the owner must decide"),
        ("pr-open: https://github.com/o/r/pull/1", "pr-open", "https://github.com/o/r/pull/1"),
        ("PR-open (waiting for review)", "pr-open", "waiting for review"),
        ("Done.", "done", ""),
        ("done - merged", "done", "merged"),
        ("in-progress   **Branch**: x", "in-progress", ""),
        ("", "in-progress", ""),
        ("finished", "unknown", "finished"),
        ("not done yet", "unknown", "not done yet"),
        ("done-ish", "unknown", "done-ish"),
    )

    def saved(self, line: str) -> tuple[Path, dict]:
        entry = agent("a")
        repo = fleet.repo_dir(self.root, entry)
        (repo / ".sdlc").mkdir(parents=True, exist_ok=True)
        (repo / ".sdlc" / "context.md").write_text(f"# Saved context\n{line}\n")
        return repo, entry

    def test_the_first_word_is_the_status_and_the_rest_its_reason(self) -> None:
        for value, word, reason in self.forms:
            for label in ("**Status**: ", "**Status:** "):
                with self.subTest(line=label + value):
                    repo, entry = self.saved(label + value)
                    found = fleet.read_status(self.root, entry)
                    self.assertEqual((found["status"], found.get("reason", "")), (word, reason))
                    self.assertEqual(fleet_state.saved_status(repo), word)
                    self.assertEqual(fleet_status.shown_status(value.split("   ")[0] or "in-progress"), word)

    def test_the_gate_form_keeps_its_meaning(self) -> None:
        repo, entry = self.saved("**Status**: blocked:push")
        found = fleet.read_status(self.root, entry)
        self.assertEqual((found["status"], found["gate"]), ("blocked", "push"))
        self.assertEqual((fleet_state.saved_status(repo), fleet_status.shown_status("blocked:push")), ("blocked:push",) * 2)
        _, entry = self.saved("**Status**: blocked:push was denied twice")
        self.assertNotIn("gate", fleet.read_status(self.root, entry))

    def test_an_unknown_word_counts_as_at_work_and_never_as_done(self) -> None:
        entry = agent("a")
        status = {"a": {"status": "unknown", "pr": None}}
        self.assertEqual(fleet.classify(entry, status)[0], "running")

    def test_the_report_to_the_orchestrator_says_the_same_word(self) -> None:
        self.assertEqual(notify.fields_of("**Status**: Blocked - why\n**PR**: none\n")["Status"], "blocked - why")
        self.assertEqual(notify.fields_of("**Status:** DONE\n")["Status"], "done")


class GateValues(Root):
    """What the running hooks read, which no load check stands in front of."""

    def live(self, chosen, **extra) -> dict:
        self.write({"name": "e", "agents": [], "gates": chosen, **extra}, self.root / ".sdlc")
        with unittest.mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": str(self.root)}):
            return gates.live()

    def test_an_invalid_value_is_the_strictest_for_its_gate_and_sets_no_other(self) -> None:
        for bad in ("check,push=auto", "auto,merge=auto", "x=y", 3, None, ["auto"]):
            with self.subTest(value=bad):
                found = self.live({"commit": bad, "push": "ask"}, autopilot=True)
                self.assertEqual((found["commit"], found["push"]), ("check", "ask"))
                self.assertEqual(self.live({"merge": bad}, autopilot=True)["merge"], "ask")
                self.assertEqual(self.live({"review": bad})["review"], "require")

    def test_only_the_value_true_is_autopilot(self) -> None:
        for bad in ("false", "true", 1, 0, None, [], {}):
            with self.subTest(autopilot=bad):
                found = self.live({}, autopilot=bad)
                self.assertEqual((found["push"], found["merge"], found["clone_delete"], found["review"]), ("ask", "ask", "ask", "require"))
        self.assertEqual(self.live({}, autopilot=True)["merge"], "auto")
        self.assertEqual(self.live({}, autopilot=False)["launch"], "auto", "absent and false keep the defaults")

    def test_an_invalid_name_adds_no_gate(self) -> None:
        found = self.live({"x,push": "auto", "y=1,merge": "auto"})
        self.assertEqual((found["push"], found["merge"]), ("ask", "ask"))
        self.assertNotIn("x", gates.encode({"gates": {"x,push": "auto"}}))


if __name__ == "__main__":
    unittest.main()
