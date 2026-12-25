"""Fleet operations: watcher, busy-agent inbox, pause, agents table, check slots. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import select
import shlex
import subprocess
import sys
import tempfile
import types
import unittest
import unittest.mock

from test_fleet_slices import ROOT, bus, clone_dir, fleet, make_root
import fleetpatch  # noqa: E402
from test_scripts import HERMETIC as BASE_ENV, SCRATCH_DATA

HERMETIC = {**BASE_ENV, "SDLC_DATA_DIR": SCRATCH_DATA}


def setUpModule() -> None:
    """These tests wake and check in-process; the rows they write go to a scratch folder, never the developer's log."""
    scratch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()})
    scratch.start()
    unittest.addModuleCleanup(scratch.stop)


def watcher_clock(sleep):
    """Replace the watcher's clock only: patching time.sleep also counted the sleeps inside subprocess waits, so under load the ticks ran out."""
    return unittest.mock.patch.object(sys.modules["fleet_watch"], "time", types.SimpleNamespace(sleep=sleep))


def watch_ticks(root, ticks: int) -> None:
    """Run the watcher for a number of sleeps, then interrupt it."""
    left = iter(range(ticks))

    def nap(_):
        if next(left, None) is None:
            raise KeyboardInterrupt

    with watcher_clock(nap), fleetpatch.patch("listed_sessions", return_value=[]), fleetpatch.patch("plugin_commit", return_value="a"), \
            fleetpatch.patch("listing_or_none", return_value=[]):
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

        with fleetpatch.patch("watch_signature", side_effect=signature), fleetpatch.patch("orchestrate", return_value={}) as step, \
                fleetpatch.patch("wake_now", return_value=True) as wake:
            watch_ticks(root, 3)
        self.assertEqual((len(calls), step.call_count, wake.call_count), (4, 1, 1))
        log = (root / bus.ORCHESTRATOR / "watch.log").read_text()
        self.assertIn("boom at start", log)
        self.assertIn("boom later", log)

    def test_a_failing_step_still_wakes_the_orchestrator_and_is_not_repeated(self) -> None:
        root = make_root()
        with fleetpatch.patch("watch_signature", side_effect=["a|x|unread=0", "b|x|unread=0", "b|x|unread=0"]), \
                fleetpatch.patch("orchestrate", side_effect=RuntimeError("gh down")) as step, \
                fleetpatch.patch("wake_now", return_value=True) as wake:
            watch_ticks(root, 2)
        self.assertEqual((step.call_count, wake.call_count), (1, 1))
        self.assertIn("gh down", (root / bus.ORCHESTRATOR / "watch.log").read_text())

    def test_the_watcher_ends_when_the_fleet_is_gone(self) -> None:
        root = make_root()
        (root / ".sdlc" / "fleet.json").unlink()
        with watcher_clock(unittest.mock.MagicMock(side_effect=[None, AssertionError("still looping")])):
            self.assertEqual(fleet.watch(root), 0)

    def step(self, root, *, run: bool, done: bool) -> int:
        current = {"epic": "epic", "ready": [], "blocked": {}, "running": [], "done": ["api"] if done else []}
        with fleetpatch.patch("waves", return_value=current), fleetpatch.patch("base_moved", return_value=None), \
                fleetpatch.patch("prune", return_value={}), fleetpatch.patch("start_watch") as start:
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
        with fleetpatch.patch("listed_sessions", return_value=[]):
            self.assertEqual(fleet.status_report(root)["watcher"], "dead")
            pid_file.write_text(str(os.getpid()))
            self.assertEqual(fleet.status_report(root)["watcher"], "alive")
            pid_file.write_text("999999999")
            self.assertEqual(fleet.status_report(root)["watcher"], "dead")


class BusyAgentInbox(unittest.TestCase):
    """A busy agent gets no prompt, so a PostToolUse hook on Bash hands it the unread messages."""

    def hook(self, root, event: dict) -> str:
        env = {**HERMETIC, "SDLC_FLEET_ROOT": str(root), "SDLC_AGENT_NAME": "api"}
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

    def test_the_read_cursor_is_replaced_whole_never_truncated(self) -> None:
        root = make_root()
        bus.send((root, bus.ORCHESTRATOR), "api", "one")
        bus.inbox(root, "api")
        before = (root / "api" / "inbox.cursor").read_text()
        bus.send((root, bus.ORCHESTRATOR), "api", "two")
        with unittest.mock.patch.object(bus.os, "replace", side_effect=OSError("crash mid-write")), self.assertRaises(OSError):
            bus.inbox(root, "api")
        self.assertEqual((root / "api" / "inbox.cursor").read_text(), before)

    def test_the_hook_runs_after_bash(self) -> None:
        post = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["PostToolUse"]
        self.assertTrue(any("Bash" in e["matcher"].split("|") and any(h["command"].endswith('dispatch.py" PostToolUse') for h in e["hooks"]) for e in post))


def quiet_main(root, *argv):
    """fleet.main against this root with output captured: (exit code, printed text)."""
    out = io.StringIO()
    with unittest.mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": str(root)}), contextlib.redirect_stdout(out):
        return fleet.main(list(argv)), out.getvalue()


class Pause(unittest.TestCase):
    def paused(self, session: str = "stopped"):
        root = make_root()
        with fleetpatch.patch("session_state", return_value=session):
            code, _ = quiet_main(root, "pause", "api")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads((root / bus.ORCHESTRATOR / "held.json").read_text()), ["api"])
        return root

    def test_a_held_agent_is_not_woken_by_any_path(self) -> None:
        root = self.paused()
        running = {"running": [{"name": "api", "status": "in-progress", "cannot_land_until": []}]}
        with fleetpatch.patch("session_state", return_value="stopped"), \
                fleetpatch.patch("wake_command", return_value="true"), unittest.mock.patch.object(fleet.subprocess, "run") as ran:
            self.assertEqual(fleet.wake_waiting(root, running, run=True), ([], []))
            self.assertEqual(fleet.wake_waiting(root, running, run=False), ([], []))
            self.assertFalse(fleet.wake_now(root, "api", "go"))
            self.assertEqual(fleet.active(root), [])
            self.assertEqual(quiet_main(root, "wake", "api", "--run")[0], 2)
        ran.assert_not_called()

    def test_a_held_agent_is_not_launched_or_reset(self) -> None:
        root = self.paused()
        with unittest.mock.patch.object(fleet.subprocess, "run") as ran:
            self.assertEqual(fleet.launch_new(root, ["api"], run=True), [])
            self.assertEqual(quiet_main(root, "launch", "api", "--run")[0], 2)
            self.assertEqual(quiet_main(root, "reset", "api", "--run")[0], 2)
        ran.assert_not_called()

    def test_status_reports_it_and_resume_lifts_the_hold(self) -> None:
        root = self.paused()
        with fleetpatch.patch("listed_sessions", return_value=[]):
            self.assertTrue(fleet.status_report(root)["agents"][0]["held"])
            self.assertEqual(fleet.waves(root)["held"], ["api"])
            self.assertIn("(paused)", fleet.agents_table(root))
            self.assertEqual(quiet_main(root, "resume", "api")[0], 0)
            self.assertFalse(fleet.status_report(root)["agents"][0]["held"])
            self.assertEqual(fleet.waves(root)["held"], [])

    def test_a_busy_agent_is_told_and_an_unknown_name_is_refused(self) -> None:
        root = self.paused(session="busy")
        self.assertIn("paused", bus.inbox(root, "api")[0]["text"])
        self.assertEqual(quiet_main(root, "pause", "nobody")[0], 2)
        self.assertEqual(quiet_main(root, "resume")[0], 2)

    def test_the_stop_gate_lets_a_held_agent_end_its_turn(self) -> None:
        root = make_root()
        sdlc = clone_dir(root)
        subprocess.run(["git", "init", "-q", str(sdlc.parent)], check=True)
        (sdlc / "plan.md").write_text("- Slice 1: x\n")
        env = {**HERMETIC, "SDLC_AGENT_WORKSPACE": str(root / "api"), "SDLC_AGENT_NAME": "api", "SDLC_FLEET_ROOT": str(root)}
        stop = lambda: subprocess.run([sys.executable, str(ROOT / "scripts" / "stopgate.py")], input="{}", env=env, capture_output=True, text=True, check=True).stdout
        self.assertIn("block", stop())
        (sdlc / "nudged-at").unlink()
        with fleetpatch.patch("session_state", return_value="stopped"):
            quiet_main(root, "pause", "api")
        self.assertEqual(stop(), "")


class AgentsTable(unittest.TestCase):
    """A session can lose its fleet name, so the table finds each by its recorded id and shows the title it has now."""

    def renamed(self):
        root = make_root()
        (root / bus.ORCHESTRATOR).mkdir()
        (root / bus.ORCHESTRATOR / "sessions.json").write_text(json.dumps({"api": "abcdef123456"}))
        sdlc = clone_dir(root)
        (sdlc / "context.md").write_text("**Status**: blocked\n**PR**: https://github.com/o/api/pull/7\n")
        return root, [{"sessionId": "abcdef123456", "name": "fix the payment form", "status": "busy"}]

    def test_one_row_per_session_with_status_state_title_and_pr(self) -> None:
        root, rows = self.renamed()
        with fleetpatch.patch("listed_sessions", return_value=rows) as listing:
            code, out = quiet_main(root, "agents")
        self.assertEqual((code, listing.call_count), (0, 1))
        header, api, orchestrator = out.splitlines()
        self.assertEqual(header.split(), ["AGENT", "STATUS", "SESSION", "TITLE", "PR"])
        for cell in ("api", "blocked", "busy", "fix the payment form", "https://github.com/o/api/pull/7"):
            self.assertIn(cell, api)
        self.assertEqual(orchestrator.split(), ["orchestrator", "-", "absent", "-", "-"])

    def test_view_prints_the_table_before_the_agent_view_command(self) -> None:
        root, rows = self.renamed()
        with fleetpatch.patch("listed_sessions", return_value=rows):
            _, out = quiet_main(root, "view")
        self.assertIn("fix the payment form", out)
        self.assertEqual(out.splitlines()[-1], f"claude agents --cwd {root}")

    def test_the_sessions_skill_uses_the_table(self) -> None:
        self.assertIn('fleet.py" agents', (ROOT / "skills" / "sessions" / "SKILL.md").read_text())


class CheckSlots(unittest.TestCase):
    def repo(self, slots, command: str = "true"):
        root = make_root()
        spec = json.loads((root / ".sdlc" / "fleet.json").read_text())
        (root / ".sdlc" / "fleet.json").write_text(json.dumps(spec if slots is None else {**spec, "check_slots": slots}))
        sdlc = clone_dir(root)
        subprocess.run(["git", "init", "-q", str(sdlc.parent)], check=True)
        (sdlc / "stack.json").write_text(json.dumps({"commands": {"test": command}, "check": ["test"]}))
        return root, sdlc.parent, {**HERMETIC, "SDLC_FLEET_ROOT": str(root)}

    def check(self, repo, env):
        return subprocess.Popen([sys.executable, str(ROOT / "scripts" / "check.py")], cwd=repo, env=env, stdout=subprocess.PIPE, text=True)

    def test_a_check_waits_while_every_slot_is_taken(self) -> None:
        for slots in (1, "two"):  # a value that is not a positive number tightens to one
            root, repo, env = self.repo(slots)
            (root / ".sdlc" / "slots").mkdir()
            with (root / ".sdlc" / "slots" / "0.lock").open("w") as taken:
                fcntl.flock(taken, fcntl.LOCK_EX)
                proc = self.check(repo, env)
                self.assertTrue(select.select([proc.stdout], [], [], 30)[0], "no WAIT line: fail rather than hang")
                self.assertIn("WAIT", proc.stdout.readline())
                with self.assertRaises(subprocess.TimeoutExpired):
                    proc.wait(timeout=1.5)
                fcntl.flock(taken, fcntl.LOCK_UN)
                out, _ = proc.communicate(timeout=30)
            self.assertIn("GREEN", out)

    def test_a_second_free_slot_runs_at_once(self) -> None:
        root, repo, env = self.repo(2)
        (root / ".sdlc" / "slots").mkdir()
        with (root / ".sdlc" / "slots" / "0.lock").open("w") as taken:
            fcntl.flock(taken, fcntl.LOCK_EX)
            out, _ = self.check(repo, env).communicate(timeout=30)
        self.assertNotIn("WAIT", out)
        self.assertIn("GREEN", out)

    def test_unlimited_by_default(self) -> None:
        root, repo, env = self.repo(None)
        out, _ = self.check(repo, env).communicate(timeout=30)
        self.assertIn("GREEN", out)
        self.assertFalse((root / ".sdlc" / "slots").exists())

    def test_a_check_inside_the_gate_does_not_wait_for_its_own_slot(self) -> None:
        nested = f"{shlex.quote(sys.executable)} {shlex.quote(str(ROOT / 'scripts' / 'check.py'))}"
        _, repo, env = self.repo(1, command=f"if [ -z \"$NESTED\" ]; then NESTED=1 {nested}; fi")
        out, _ = self.check(repo, env).communicate(timeout=30)
        self.assertIn("GREEN", out)
