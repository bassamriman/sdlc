"""Questions for the owner, and the words that say who acts next. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import tempfile
import unittest
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

import fleetpatch  # noqa: F401  (puts scripts/ on the path)
import bus
import fleet
import fleet_saved
import fleet_status
import fleet_status_waits
import fleet_waves
import mission
import notify
import state

AGENTS = ("api", "web")


class Fleet(unittest.TestCase):
    """A fleet of two agents, each with a repository folder; nothing reaches the real data folder or the claude CLI."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / ".sdlc").mkdir()
        spec = {"name": "e", "agents": [{"name": n, "repo": "/nonexistent/o/app.git", "branch": n} for n in AGENTS]}
        (self.root / ".sdlc" / "fleet.json").write_text(json.dumps(spec))
        for name in (*AGENTS, bus.ORCHESTRATOR):
            (self.root / name / "app" / ".sdlc").mkdir(parents=True)
        self.patch(unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": str(self.root / "data"), "CLAUDECODE": "", "CLAUDE_CODE_SESSION_ID": ""}))
        for key in ("SDLC_FLEET_ROOT", "SDLC_AGENT_NAME", "SDLC_AGENT_WORKSPACE"):
            os.environ.pop(key, None)
        self.woke = unittest.mock.MagicMock()
        self.patch(unittest.mock.patch.object(notify, "wake_orchestrator", self.woke))
        self.patch(unittest.mock.patch.object(notify, "ring_orchestrator", return_value=None))
        self.patch(unittest.mock.patch.object(bus, "wake_recipient"))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def patch(self, patcher) -> None:
        patcher.start()
        self.addCleanup(patcher.stop)

    def become(self, name: str | None) -> None:
        """This process as the session of `name`, or a terminal outside the fleet."""
        for key in ("SDLC_FLEET_ROOT", "SDLC_AGENT_NAME", "SDLC_AGENT_WORKSPACE"):
            os.environ.pop(key, None)
        if name:
            os.environ.update(SDLC_FLEET_ROOT=str(self.root), SDLC_AGENT_NAME=name, SDLC_AGENT_WORKSPACE=str(self.root / name))
        os.chdir(self.root / name / "app" if name else self.root)

    def save(self, name: str, line: str) -> None:
        (self.root / name / "app" / ".sdlc" / "context.md").write_text(f"# Saved context\n**Status**: {line}\n**PR**: none\n")

    def definition(self) -> dict:
        return fleet.load_fleet(self.root)

    def status(self, name: str) -> dict:
        return fleet.read_status(self.root, self.definition()["agents"][AGENTS.index(name)])

    def messages(self) -> list[str]:
        return [m["text"] for m in bus.all_messages(self.root)]

    def run_state(self, *args: str) -> int:
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return state.main(["state.py", "status", *args])


class Waiting(Fleet):
    def test_waiting_names_who_acts_next_and_keeps_the_reason(self) -> None:
        for line, who, reason in (("waiting:owner - which store", "owner", "which store"), ("waiting:api.", "api", ""),
                                  ("Waiting:orchestrator (a file)", "orchestrator", "a file")):
            with self.subTest(line=line):
                said = fleet_saved.status_of(line)
                self.assertEqual((said.word, said.who, said.reason), ("waiting", who, reason))

    def test_waiting_that_names_nobody_stays_free_text(self) -> None:
        for line in ("waiting", "waiting for a reply", "waiting: on a reply"):
            with self.subTest(line=line):
                self.assertEqual(fleet_saved.status_of(line).word, "unknown")

    def test_a_waiting_agent_is_at_work_and_never_done(self) -> None:
        self.save("api", "waiting:web - its endpoint")
        found = self.status("api")
        self.assertEqual((found["status"], found["who"], found["reason"]), ("waiting", "web", "its endpoint"))
        self.assertEqual(fleet.waves(self.root)["running"][0]["who"], "web")
        self.assertNotIn("api", fleet.waves(self.root)["done"])

    def test_the_script_saves_waiting_only_with_a_known_name(self) -> None:
        self.become("api")
        self.save("api", "in-progress")
        for bad in ("waiting", "waiting:nobody", "waiting:api"):
            with self.subTest(value=bad):
                self.assertEqual(self.run_state(bad), 2)
        self.assertEqual(self.run_state("waiting:web", "--reason", "its **endpoint**\nplease"), 0)
        self.assertEqual(self.status("api")["reason"], "its endpoint please")
        self.assertEqual(self.run_state("blocked:push"), 0)

    def test_the_owner_sees_who_waits_on_them_and_nobody_else(self) -> None:
        self.save("api", "waiting:owner - pick a <store>, see https://example.com/x")
        self.save("web", "waiting:api - its endpoint")
        fleet_ = self.definition()
        look = fleet_status_waits.Look(self.root, fleet_, 0.0, True, [], {a["name"]: a for a in fleet_["agents"]}, [], [])
        self.assertEqual([i.text for i in fleet_status_waits.gate_items(look)], ["api: waits on you: pick a store, see"])


class Readers(Fleet):
    def reasons(self, **entry) -> list[str]:
        with unittest.mock.patch.object(fleet_waves, "dependency_prs", return_value="PR 1"):
            return fleet_waves.wake_reasons(self.root, {"name": "api", "pr": None, "cannot_land_until": [], **entry})

    def test_landed_dependencies_wake_who_waits_for_an_agent_and_not_who_waits_for_the_owner(self) -> None:
        self.assertIn("merge dependencies landed", "".join(self.reasons(status="waiting", who="web")))
        self.assertEqual(self.reasons(status="waiting", who="owner"), [])

    def test_the_page_says_why_an_agent_waits(self) -> None:
        self.save("api", "waiting:web - its endpoint")
        page = fleet_status.Page(self.root, self.definition(), fleet_status.clock(), {})
        self.assertIn("saved waiting:web", fleet_status.agent_lines(page)[0])
        self.assertIn("reason: its endpoint", fleet_status.agent_lines(page)[0])
        self.assertNotIn("(waits on", fleet_status.agent_lines(page)[0])

    def test_waiting_on_the_owner_counts_as_a_blocked_spell(self) -> None:
        start = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
        rows = [{"kind": "status", "agent": "api", "status": value, "ts": (start + dt.timedelta(minutes=at)).isoformat()}
                for value, at in (("waiting:owner", 0), ("in-progress", 5), ("waiting:web", 10), ("in-progress", 20))]
        spells = mission.blocked_spells(rows, [], start + dt.timedelta(minutes=30))
        self.assertEqual(spells["ended by the agent"], {"spells": 1, "minutes": 5.0})


class Repeats(Fleet):
    def test_the_same_word_and_reason_is_reported_once(self) -> None:
        self.become("api")
        for text in ("status waiting:owner - a; pr none", "status waiting:owner - a; pr none", "status waiting:owner - b; pr none",
                     "status in-progress; pr none", "status waiting:owner - b; pr none"):
            notify.notify(text)
        self.assertEqual([t.split(";")[0] for t in self.messages()],
                         ["status waiting:owner - a", "status waiting:owner - b", "status in-progress", "status waiting:owner - b"])
        self.assertEqual(self.woke.call_count, 4)

    def test_other_messages_are_never_dropped(self) -> None:
        self.become("api")
        notify.notify("api is stopped")
        notify.notify("api is stopped")
        self.assertEqual(len(self.messages()), 2)


if __name__ == "__main__":
    unittest.main()
