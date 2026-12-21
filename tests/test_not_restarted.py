"""A live fleet session is never restarted just to deliver a message. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path

# isort: off
from test_fleet_slices import fleet, make_root  # first: it puts scripts/ on the path

import bus
import fleet_sessions
import fleet_wakes
import fleetpatch
# isort: on

SID = "cccccccc-1111-2222-3333-444444444444"


def setUpModule() -> None:
    scratch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()})
    scratch.start()
    unittest.addModuleCleanup(scratch.stop)


def later(seconds: float):
    return unittest.mock.patch.object(fleet_wakes.time, "time", return_value=fleet_wakes.time.time() + seconds)


def said(root: Path, text: str = "hi", to: str = "api") -> str:
    bus.send((root, bus.ORCHESTRATOR), to, text)
    return str(fleet_wakes.unread_key(root, to))


def wake(root: Path, keys=(), *, state: str = "idle", quiet: float | None = 10_000, **kwargs):
    """(result, stops, resumes) of one attempt against a session in `state` whose job record is `quiet` seconds old."""
    with fleetpatch.patch("session_state", return_value=state), fleetpatch.patch("wake_command", return_value="true"), \
            fleetpatch.patch("session_row", return_value={"sessionId": SID}), fleetpatch.patch("quiet_seconds", return_value=quiet), \
            fleetpatch.patch("confirm_gone", return_value=True), \
            fleetpatch.patch("stop_and_wait", return_value=True) as stop, fleetpatch.patch("resume_with", return_value="sent") as resume:
        result = fleet_sessions.attempt_wake(root, "api", "go", list(keys), **kwargs)
    return result, stop.call_count, resume.call_count


class LiveSessionsStayUp(unittest.TestCase):
    def test_a_fresh_message_never_stops_an_idle_session(self) -> None:
        root = make_root()
        self.assertEqual(wake(root, [said(root)]), ("live", 0, 0))

    def test_a_message_unread_past_the_limit_with_the_session_idle_all_along_restarts_it(self) -> None:
        root = make_root()
        key = said(root)
        with later(901):
            self.assertEqual(wake(root, [key]), ("sent", 1, 1))
        log = (root / "orchestrator" / "restarts.log").read_text()
        self.assertIn("api restart sent: unread 901s", log)

    def test_a_session_that_was_active_lately_or_has_no_job_record_is_left_alone(self) -> None:
        root = make_root()
        key = said(root)
        with later(901):
            self.assertEqual((wake(root, [key], quiet=60)[0], wake(root, [key], quiet=None)[0]), ("live", "live"))

    def test_a_reason_that_is_no_message_never_stops_a_live_session(self) -> None:
        root = make_root()
        self.assertEqual(wake(root, ["deps:x"]), ("live", 0, 0))

    def test_one_restart_per_cooldown(self) -> None:
        root = make_root()
        said(root, "one")
        with later(901):
            self.assertEqual(wake(root, ["unread:1"]), ("sent", 1, 1))
        with later(1700):
            self.assertEqual(wake(root, ["unread:2"]), ("cooldown", 0, 0))
        with later(1900):
            self.assertEqual(wake(root, ["unread:2"]), ("sent", 1, 1))

    def test_a_process_that_is_gone_is_resumed_at_once(self) -> None:
        root = make_root()
        self.assertEqual(wake(root, [said(root)], state="stopped"), ("sent", 0, 1))

    def test_a_gone_process_is_resumed_without_an_unread_wait_once_per_cooldown(self) -> None:
        root = make_root()
        self.assertEqual(wake(root, ["deps:x"], state="stopped"), ("sent", 0, 1))
        with later(600):
            self.assertEqual(wake(root, ["landed:y"], state="stopped"), ("cooldown", 0, 0))
        with later(901):
            self.assertEqual(wake(root, ["landed:y"], state="stopped"), ("sent", 0, 1))

    def test_force_restart_stops_a_busy_session_but_never_one_waiting_on_a_human(self) -> None:
        root = make_root()
        self.assertEqual(wake(root, state="busy", force=True), ("sent", 1, 1))
        self.assertEqual(wake(root, state="waiting", force=True), ("waiting", 0, 0))


class Rings(unittest.TestCase):
    def session(self):
        return unittest.mock.patch.dict(os.environ, {"CLAUDECODE": "1", "SDLC_AGENT_NAME": ""})

    def test_a_pending_ring_holds_off_every_wake_of_that_agent(self) -> None:
        root = make_root({"message": "auto"})
        said(root)
        with later(2000):
            with self.session(), fleetpatch.patch("session_state", return_value="idle"):
                self.assertIsNotNone(fleet_wakes.ring(root, "api"))
            self.assertEqual(wake(root, ["another:key"]), ("pending", 0, 0))
        with later(2000 + fleet_wakes.RING_GRACE + 1):
            self.assertEqual(wake(root, ["another:key"]), ("sent", 1, 1))

    def test_the_same_message_is_rung_once_so_the_grace_cannot_be_renewed(self) -> None:
        root = make_root({"message": "auto"})
        said(root)
        with self.session(), fleetpatch.patch("session_state", return_value="idle"):
            self.assertIsNotNone(fleet_wakes.ring(root, "api"))
            self.assertIsNone(fleet_wakes.ring(root, "api"))

    def test_a_broadcast_rings_every_live_idle_recipient(self) -> None:
        root = make_root({"message": "auto"})
        bus.send((root, "web"), "all", "heads up")
        out = io.StringIO()
        with self.session(), fleetpatch.patch("session_state", return_value="idle"), contextlib.redirect_stdout(out):
            bus.ring_recipient(root, "web", "all")
        self.assertEqual([to for to in ("sdlc/epic/api", "sdlc/epic/orchestrator") if f'to="{to}"' in out.getvalue()],
                         ["sdlc/epic/api", "sdlc/epic/orchestrator"])

    def test_fanout_and_orchestrate_print_the_rings(self) -> None:
        for command in (["fanout", "freeze", "--run"], ["orchestrate", "--run"]):
            root = make_root({"message": "auto"})
            bus.send((root, bus.ORCHESTRATOR), "api", "hi")
            out = io.StringIO()
            with self.session(), fleetpatch.patch("session_state", return_value="idle"), fleetpatch.patch("wake_now", return_value=False), \
                    fleetpatch.patch("orchestrate", return_value={}), contextlib.redirect_stdout(out):
                fleet.dispatch(root, command[0], command[1:])
            self.assertIn('sdlc/epic/api', out.getvalue(), command)


BUSY = {"sessionId": SID, "id": SID[:8], "name": "sdlc/epic/api", "status": "busy", "pid": 1}


class Stuck(unittest.TestCase):
    def alarms(self, root, row, quiet: float) -> list[str]:
        with fleetpatch.patch("quiet_seconds", return_value=quiet), fleetpatch.patch("active", return_value=["api"]), \
                fleetpatch.patch("tell_owner") as told:
            fleet.stall_alarms(root, [row])
        return [c.args[1] for c in told.call_args_list]

    def test_the_owner_is_told_once_how_to_stop_a_stuck_session(self) -> None:
        root = make_root()
        first = self.alarms(root, BUSY, 700)
        self.assertEqual(len(first), 1)
        self.assertIn("fleet.py wake api --force-restart --run", first[0])
        self.assertEqual(self.alarms(root, BUSY, 800), [])
        self.assertEqual(self.alarms(root, BUSY, 5), [])
        self.assertEqual(len(self.alarms(root, BUSY, 700)), 1, "a new silence is told again")

    def test_a_quiet_session_within_the_limit_is_not_stuck(self) -> None:
        self.assertEqual(self.alarms(make_root(), BUSY, 500), [])

    def test_a_stuck_agent_is_not_reported_as_stalled_or_woken(self) -> None:
        current = {"running": [{"name": "api", "status": "in-progress", "cannot_land_until": []}]}
        with fleetpatch.patch("session_state", return_value="stuck"), fleetpatch.patch("wake_now") as woke:
            self.assertEqual(fleet.wake_waiting(make_root(), current, run=True), ([], []))
        woke.assert_not_called()


class BaseMoved(unittest.TestCase):
    def moved(self):
        root = make_root()
        (root / bus.ORCHESTRATOR).mkdir(exist_ok=True)
        (root / bus.ORCHESTRATOR / "base.sha").write_text("a" * 40)
        with fleetpatch.patch("base_sha", return_value="b" * 40), fleetpatch.patch("session_state", return_value="idle"), \
                fleetpatch.patch("wake_now") as woke:
            fleet.base_moved(root, fleet.load_fleet(root), run=True)
        return root, woke

    def test_the_broadcast_wakes_and_restarts_nobody(self) -> None:
        root, woke = self.moved()
        woke.assert_not_called()
        self.assertIsNone(fleet_wakes.unread_key(root, "api"))
        with later(5000):
            self.assertEqual(wake(root, ["deps:x"]), ("live", 0, 0))

    def test_it_is_still_unread_and_reaches_the_agent_by_its_hooks(self) -> None:
        root = self.moved()[0]
        self.assertIn("moved to", bus.pending(root, "api")[0]["text"])
        self.assertIn("moved to", bus.inbox(root, "api")[0]["text"])


class NonMessageReasons(unittest.TestCase):
    def test_a_live_idle_agent_gets_the_reason_on_its_bus_once(self) -> None:
        root = make_root()
        current = {"running": [{"name": "api", "status": "in-progress", "cannot_land_until": []}]}
        with fleetpatch.patch("session_state", return_value="idle"), fleetpatch.patch("wake_now", return_value=False):
            fleet.wake_waiting(root, current, run=True)
            bus.inbox(root, "api")
            fleet.wake_waiting(root, current, run=True)
        self.assertEqual([r["text"].count("stopped with") for r in bus.all_messages(root)], [1])


class ManualWake(unittest.TestCase):
    def run_wake(self, root, *args, state="idle", env=None):
        out = io.StringIO()
        with fleetpatch.patch("session_state", return_value=state), fleetpatch.patch("wake_command", return_value="true"), \
                fleetpatch.patch("sync"), fleetpatch.patch("wake_now", return_value=True) as woke, \
                unittest.mock.patch.dict(os.environ, {"SDLC_AGENT_NAME": "", **(env or {})}), contextlib.redirect_stdout(out):
            code = fleet.wake(root, list(args))
        return code, out.getvalue(), woke

    def test_the_text_for_a_live_session_is_posted_not_lost(self) -> None:
        root = make_root()
        code = self.run_wake(root, "api", "rebase now", "--run")[0]
        self.assertEqual((code, [r["text"] for r in bus.pending(root, "api")]), (0, ["rebase now"]))
        self.assertEqual(self.run_wake(root, "orchestrator", "look", "--run")[0], 0)
        self.assertEqual([r["text"] for r in bus.pending(root, "orchestrator")], ["look"])

    def test_force_restart_of_a_gone_process_is_refused(self) -> None:
        code, out, woke = self.run_wake(make_root(), "api", "--force-restart", "--run", state="stopped")
        self.assertEqual((code, woke.call_count), (2, 0))
        self.assertIn("no process", out)

    def test_force_restart_is_the_orchestrators_or_a_humans(self) -> None:
        root = make_root()
        woke = self.run_wake(root, "api", "--force-restart", "--run", state="busy")[2]
        self.assertTrue(woke.call_args.kwargs["force"])
        code, out, woke = self.run_wake(root, "api", "--force-restart", "--run", env={"SDLC_AGENT_NAME": "web"})
        self.assertEqual((code, woke.call_count), (2, 0))
        self.assertIn("orchestrator", out)


if __name__ == "__main__":
    unittest.main()
