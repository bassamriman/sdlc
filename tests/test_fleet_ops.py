"""Fleet operations: watcher, busy-agent inbox, pause, agents table, check slots. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
import unittest.mock

from test_fleet_slices import ROOT, bus, fleet, make_root


def watch_ticks(root, ticks: int) -> None:
    """Run the watcher for a number of sleeps, then interrupt it."""
    left = iter(range(ticks))

    def nap(_):
        if next(left, None) is None:
            raise KeyboardInterrupt

    with unittest.mock.patch.object(fleet.time, "sleep", side_effect=nap):
        try:
            fleet.watch(root)
        except KeyboardInterrupt:
            pass


class Watcher(unittest.TestCase):
    def test_an_error_in_one_iteration_is_logged_and_the_watcher_keeps_going(self) -> None:
        root = make_root()
        seen = iter([RuntimeError("boom at start"), "a|x|unread=0", ValueError("boom later"), "b|x|unread=0"])
        calls = []

        def signature(_):
            calls.append(1)
            value = next(seen)
            if isinstance(value, Exception):
                raise value
            return value

        with unittest.mock.patch.object(fleet, "watch_signature", side_effect=signature), unittest.mock.patch.object(fleet, "orchestrate", return_value={}), \
                unittest.mock.patch.object(fleet, "wake_now", return_value=True):
            watch_ticks(root, 3)
        self.assertEqual(len(calls), 4)
        log = (root / bus.ORCHESTRATOR / "watch.log").read_text()
        self.assertIn("boom at start", log)
        self.assertIn("boom later", log)

    def test_the_watcher_ends_when_the_fleet_is_gone(self) -> None:
        root = make_root()
        (root / ".sdlc" / "fleet.json").unlink()
        with unittest.mock.patch.object(fleet.time, "sleep", side_effect=[None, AssertionError("still looping")]):
            self.assertEqual(fleet.watch(root), 0)

    def step(self, root, *, run: bool, done: bool) -> int:
        current = {"epic": "epic", "ready": [], "blocked": {}, "running": [], "done": ["api"] if done else []}
        with unittest.mock.patch.object(fleet, "waves", return_value=current), unittest.mock.patch.object(fleet, "base_moved", return_value=None), \
                unittest.mock.patch.object(fleet, "prune", return_value={}), unittest.mock.patch.object(fleet, "start_watch") as start:
            fleet.orchestrate(root, run=run)
        return start.call_count

    def test_orchestrate_run_restarts_the_watcher_until_the_epic_is_done(self) -> None:
        root = make_root()
        self.assertEqual(self.step(root, run=True, done=False), 1)
        self.assertEqual(self.step(root, run=False, done=False), 0)
        self.assertEqual(self.step(root, run=True, done=True), 0)

    def test_status_says_whether_the_watcher_is_alive(self) -> None:
        root = make_root()
        pid_file = root / bus.ORCHESTRATOR / "watch.pid"
        pid_file.parent.mkdir()
        with unittest.mock.patch.object(fleet, "listed_sessions", return_value=[]):
            self.assertEqual(fleet.status_report(root)["watcher"], "dead")
            pid_file.write_text(str(os.getpid()))
            self.assertEqual(fleet.status_report(root)["watcher"], "alive")
            pid_file.write_text("999999999")
            self.assertEqual(fleet.status_report(root)["watcher"], "dead")


class BusyAgentInbox(unittest.TestCase):
    """A busy agent gets no prompt, so a PostToolUse hook on Bash hands it the unread messages."""

    def hook(self, root, event: dict) -> str:
        env = {**os.environ, "SDLC_FLEET_ROOT": str(root), "SDLC_AGENT_NAME": "api"}
        return subprocess.run([sys.executable, str(ROOT / "scripts" / "bus.py"), "deliver"], input=json.dumps(event), env=env,
                              capture_output=True, text=True, check=True).stdout

    def test_unread_messages_arrive_once_as_additional_context(self) -> None:
        root = make_root()
        self.assertEqual(self.hook(root, {}), "")
        bus.send((root, bus.ORCHESTRATOR), "api", "the contract changed")
        out = json.loads(self.hook(root, {}))["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "PostToolUse")
        self.assertIn("orchestrator -> api: the contract changed", out["additionalContext"])
        self.assertEqual(self.hook(root, {}), "")

    def test_a_subagent_does_not_consume_the_agents_messages(self) -> None:
        root = make_root()
        bus.send((root, bus.ORCHESTRATOR), "api", "stop")
        self.assertEqual(self.hook(root, {"agent_id": "a1"}), "")
        self.assertEqual(bus.unread_count(root, "api"), 1)

    def test_a_second_message_in_the_same_second_is_not_lost(self) -> None:
        root = make_root()
        bus.send((root, bus.ORCHESTRATOR), "api", "one")
        bus.inbox(root, "api")
        bus.send((root, bus.ORCHESTRATOR), "api", "two")
        self.assertEqual([r["text"] for r in bus.inbox(root, "api")], ["two"])

    def test_the_hook_runs_after_bash(self) -> None:
        post = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["PostToolUse"]
        self.assertTrue(any(e["matcher"] == "Bash" and any(h["command"].endswith('bus.py" deliver') for h in e["hooks"]) for e in post))
