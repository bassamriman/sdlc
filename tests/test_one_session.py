"""At most one live session per agent. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path

# isort: off
import test_0hermetic  # noqa: F401  (a lone run of this module must not reach the real claude CLI)
from test_fleet_slices import fleet, make_root  # first: it puts scripts/ on the path

import bus
import fleet_sessions
import fleetpatch
# isort: on

OLD = "dddddddd-1111-2222-3333-444444444444"
NEW = "eeeeeeee-1111-2222-3333-444444444444"


def setUpModule() -> None:
    scratch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()})
    scratch.start()
    unittest.addModuleCleanup(scratch.stop)


def row(sid: str = OLD, *, started: int = 1, status: str = "busy", name: str = "api") -> dict:
    return {"sessionId": sid, "id": sid[:8], "name": f"sdlc/epic/{name}", "pid": os.getpid(), "startedAt": started, "status": status}


class World:
    """The listing claude gives, and every command the fleet runs."""

    def __init__(self, root: Path, listing: list[dict] | None) -> None:
        self.root, self.listing, self.ran, self.out = root, listing, [], io.StringIO()

    def run(self, command, *args, **kwargs):
        self.ran.append(command)
        if "--bg" in str(command):
            self.listing = [*(self.listing or []), row()]
        return unittest.mock.Mock(returncode=0, stdout="", stderr="")

    @contextlib.contextmanager
    def on(self):
        with fleetpatch.patch("listing_or_none", side_effect=lambda: self.listing), \
                fleetpatch.patch("listed_sessions", side_effect=lambda: self.listing or []), \
                unittest.mock.patch.object(fleet.subprocess, "run", side_effect=self.run), \
                unittest.mock.patch.object(fleet.trust, "refusal", return_value=None), \
                fleetpatch.patch("tell_owner") as told, contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.out):
            yield told

    def starts(self) -> int:
        return sum("claude --bg" in str(c) or "--resume" in str(c) for c in self.ran)


def recorded(root: Path, file: str):
    return fleet._load(root / bus.ORCHESTRATOR / file, {})


class OneSession(unittest.TestCase):
    def test_launch_records_itself_so_orchestrate_starts_no_second(self) -> None:
        world = World(make_root(), [])
        with world.on():
            fleet.launch(world.root, ["api", "--run"])
            self.assertEqual(fleet.launch_new(world.root, ["api"], run=True), [])
        self.assertEqual((world.starts(), recorded(world.root, "launched.json")), (1, ["api"]))
        self.assertIn("api", recorded(world.root, "launched_at.json"))

    def test_a_second_launch_is_refused_with_the_running_id(self) -> None:
        world = World(make_root(), [row()])
        with world.on():
            code = fleet.launch(world.root, ["api", "--run"])
        self.assertEqual((code != 0, world.starts()), (True, 0))
        self.assertIn(OLD[:8], world.out.getvalue())
        self.assertEqual(recorded(world.root, "sessions.json"), {"api": OLD})
        self.assertEqual(recorded(world.root, "launched.json"), ["api"])

    def test_orchestrate_adopts_a_session_it_did_not_start(self) -> None:
        world = World(make_root(), [row()])
        with world.on():
            self.assertEqual(fleet.launch_new(world.root, ["api"], run=True), [])
        self.assertEqual((world.starts(), recorded(world.root, "launched.json")), (0, ["api"]))

    def test_a_listing_that_could_not_be_read_starts_nothing(self) -> None:
        world = World(make_root(), None)
        with world.on():
            fleet.launch(world.root, ["api", "--run"])
            fleet.launch_new(world.root, ["api"], run=True)
        self.assertEqual(world.starts(), 0)

    def test_up_starts_no_second_orchestrator(self) -> None:
        world = World(make_root(), [row(name="orchestrator")])
        with world.on(), fleetpatch.patch("session_state", return_value="absent"), fleetpatch.patch("start_watch"), \
                fleetpatch.patch("sync"):
            fleet.up(world.root, run=True)
        self.assertEqual(world.starts(), 0)

    def test_a_resume_beside_a_live_copy_is_not_attempted(self) -> None:
        world = World(make_root(), [row(NEW)])
        with world.on(), fleetpatch.patch("session_state", return_value="stopped"), fleetpatch.patch("wake_command", return_value="x --resume"), \
                fleetpatch.patch("session_id", return_value=OLD):
            self.assertEqual(fleet_sessions.attempt_wake(world.root, "api", "go"), "running")
        self.assertEqual(world.starts(), 0)


class Duplicates(unittest.TestCase):
    def dedupe(self, status: str, times: int = 1):
        world = World(make_root(), [row(), row(NEW, started=2, status=status)])
        fleet._store(fleet.sessions_file(world.root), {"api": OLD})
        with world.on() as told:
            for _ in range(times):
                fleet.one_each(world.root)
        return world, told

    def test_the_recorded_session_is_kept_and_an_idle_copy_stopped_and_told_once(self) -> None:
        world, told = self.dedupe("idle", times=2)
        self.assertEqual(world.ran[0], ["claude", "stop", NEW[:8]])
        told.assert_called_once()
        self.assertIn(NEW[:8], told.call_args.args[1])

    def test_a_busy_copy_is_reported_and_never_stopped(self) -> None:
        world, told = self.dedupe("busy")
        self.assertEqual(world.ran, [])
        told.assert_called_once()

    def test_the_listing_never_repoints_the_record_at_a_newer_copy(self) -> None:
        root = make_root()
        fleet._store(fleet.sessions_file(root), {"api": OLD})
        self.assertEqual(fleet.session_id(root, "api", [row(), row(NEW, started=2)]), OLD)
        self.assertEqual(recorded(root, "sessions.json"), {"api": OLD})

    def test_with_no_record_the_oldest_live_one_is_kept(self) -> None:
        self.assertEqual(fleet.session_id(make_root(), "api", [row(NEW, started=2), row()]), OLD)


class Watcher(unittest.TestCase):
    def test_the_watchers_own_step_leaves_the_orchestrators_messages_unread(self) -> None:
        root = make_root()
        bus.send((root, "api"), bus.ORCHESTRATOR, "need a decision")
        world = World(root, [])
        with world.on(), fleetpatch.patch("retry_owed"), fleetpatch.patch("wake_now", return_value=False), \
                fleetpatch.patch("start_watch"), fleetpatch.patch("base_sha", return_value=None), fleetpatch.patch("sync"), \
                fleetpatch.patch("watch_signature", return_value="new|a=x|unread=1"):
            fleet.watch_tick(root, "old|a=x|unread=0", False)
        self.assertIn("need a decision", [r["text"] for r in bus.pending(root, bus.ORCHESTRATOR)])

    def test_the_posted_change_is_still_unread_after_the_real_step(self) -> None:
        world = World(make_root(), [])
        with world.on(), fleetpatch.patch("retry_owed"), fleetpatch.patch("wake_now", return_value=False), \
                fleetpatch.patch("start_watch"), fleetpatch.patch("base_sha", return_value=None), fleetpatch.patch("sync"), \
                fleetpatch.patch("watch_signature", return_value="new|a=x|unread=0"):
            fleet.watch_tick(world.root, "old|a=x|unread=0", False)
        self.assertEqual([r["from"] for r in bus.pending(world.root, bus.ORCHESTRATOR)], ["fleet-watch"])


class Reset(unittest.TestCase):
    def reset(self, listing):
        world = World(make_root(), listing)
        fleet._store(fleet.sessions_file(world.root), {"api": OLD}) if (world.root / "orchestrator").mkdir() is None else None
        agent = fleet.load_fleet(world.root)["agents"][0]
        with world.on(), self.assertRaises(SystemExit):
            fleet.reset_run(world.root, agent, fleet.load_fleet(world.root))
        return world

    def test_nothing_is_stopped_or_removed_when_the_reset_cannot_go_ahead(self) -> None:
        for listing in (None, [row(), row(NEW, started=2)]):
            self.assertEqual(self.reset(listing).ran, [], listing)


class Notices(unittest.TestCase):
    BUSY = row()

    def alarms(self, root: Path, quiet: float, after: float = 0) -> int:
        with fleetpatch.patch("quiet_seconds", return_value=quiet), fleetpatch.patch("active", return_value=["api"]), \
                fleetpatch.patch("tell_owner") as told, \
                unittest.mock.patch("time.time", return_value=1_000_000 + after):
            fleet.stall_alarms(root, [self.BUSY])
        return told.call_count

    def test_a_stuck_session_is_told_at_most_once_an_hour(self) -> None:
        root = make_root()
        self.assertEqual([self.alarms(root, 700), self.alarms(root, 5, 60), self.alarms(root, 700, 900), self.alarms(root, 5, 1000),
                          self.alarms(root, 700, 3700)], [1, 0, 0, 0, 1])

    def test_a_silence_held_back_is_told_once_the_hour_has_passed(self) -> None:
        root = make_root()
        self.assertEqual([self.alarms(root, 700), self.alarms(root, 5, 60), self.alarms(root, 700, 900), self.alarms(root, 4000, 3700)],
                         [1, 0, 0, 1])

    def test_a_change_that_is_no_message_reaches_the_orchestrators_bus_once(self) -> None:
        root = make_root()
        with fleetpatch.patch("listed_sessions", return_value=[]), fleetpatch.patch("retry_owed"), fleetpatch.patch("watch_step", return_value={}), \
                fleetpatch.patch("wake_now", return_value=False), fleetpatch.patch("watch_signature", return_value="new|a=x|unread=0"):
            last = fleet.watch_tick(root, "old|a=x|unread=0", False)[0]
            fleet.watch_tick(root, last, False)
        self.assertEqual(len(bus.pending(root, bus.ORCHESTRATOR)), 1)


if __name__ == "__main__":
    unittest.main()
