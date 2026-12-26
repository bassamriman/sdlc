"""Nothing in a fleet sleeps or dies unnoticed, and the owner is told only what is true. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import bus
import events
import fleet_delivery
import fleet_sessions
import fleet_status
import fleet_wakes
import test_0hermetic  # noqa: F401  (a lone run of this module must not reach the real claude CLI)
from test_fleet_slices import clone_dir, fleet, fleetpatch, make_root

SID = "cccccccc-1111-2222-3333-444444444444"


def setUpModule() -> None:
    """Rows written by wakes go to a scratch folder, never the developer's log."""
    scratch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()})
    scratch.start()
    unittest.addModuleCleanup(scratch.stop)


def row(status: str = "busy", **extra) -> dict:
    return {"sessionId": SID, "id": SID[:8], "name": "sdlc/epic/api", "status": status, **extra}


def clone_of(root: Path) -> Path:
    clone_dir(root, "api")
    return fleet.repo_dir(root, fleet.load_fleet(root)["agents"][0])


def holding(path: Path) -> subprocess.Popen:
    """Another process that holds the lock as a running check does, until killed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    script = ("import fcntl,sys,time\nf=open(sys.argv[1],'a')\nfcntl.flock(f,fcntl.LOCK_SH)\n"
              "print('held',flush=True)\ntime.sleep(60)")
    process = subprocess.Popen([sys.executable, "-c", script, str(path)], stdout=subprocess.PIPE, text=True)
    assert process.stdout is not None
    process.stdout.readline()
    return process


class TrueAlarms(unittest.TestCase):
    def alarms(self, root: Path, listed: dict, quiet: float = 700) -> list[str]:
        said: list[str] = []
        with fleetpatch.patch("quiet_seconds", return_value=quiet), fleetpatch.patch("active", return_value=["api"]), \
                fleetpatch.patch("tell_owner", side_effect=lambda _root, text: said.append(text)):
            fleet.stall_alarms(root, [listed])
        return said

    def running_check(self, root: Path) -> None:
        process = holding(clone_of(root) / ".sdlc" / "check" / "running.lock")
        assert process.stdout is not None
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)

    def test_a_silent_session_whose_clone_runs_a_check_is_no_alarm(self) -> None:
        root = make_root()
        self.running_check(root)
        self.assertEqual(self.alarms(root, row()), [])
        with fleetpatch.patch("quiet_seconds", return_value=700):
            self.assertEqual(fleet_sessions.session_state(root, "api", [row()]), "busy")

    def test_a_check_slot_that_names_the_agent_counts(self) -> None:
        root = make_root()
        slots = root / ".sdlc" / "slots"
        slots.mkdir(parents=True)
        (slots / "0.lock").write_text(json.dumps({"agent": "api", "pid": os.getpid()}))
        self.assertEqual(self.alarms(root, row()), [])

    def test_a_child_that_uses_the_processor_counts(self) -> None:
        with fleetpatch.patch("processes", return_value=[(500, 1, 0.0), (501, 500, 0.0), (502, 501, 80.0)]):
            self.assertEqual(self.alarms(make_root(), row(pid=500)), [])

    def test_no_check_and_no_working_child_alarm_with_the_evidence_and_how_to_look_first(self) -> None:
        with fleetpatch.patch("processes", return_value=[(500, 1, 0.0), (501, 500, 0.0)]):
            said = self.alarms(make_root(), row(pid=500))
        self.assertEqual(len(said), 1)
        self.assertNotIn("\n", said[0])
        for part in ("last wrote", time.strftime("%H:%M", time.localtime(time.time() - 700)), "no check", "claude attach cccccccc"):
            self.assertIn(part, said[0])
        self.assertLess(said[0].index("claude attach"), said[0].index("--force-restart"))

    def test_a_hung_ps_and_lsof_are_no_evidence(self) -> None:
        root = make_root()
        lock = clone_of(root) / ".sdlc" / "check" / "running.lock"
        lock.parent.mkdir(parents=True)
        lock.touch()
        with unittest.mock.patch.object(fleet_delivery.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)) as run:
            self.assertIsNone(fleet_delivery.working(root, "api", row(pid=500)))
        self.assertTrue(run.call_args_list)
        self.assertTrue(all(c.kwargs.get("timeout") for c in run.call_args_list))

    def test_looking_for_a_check_takes_no_lock(self) -> None:
        root = make_root()
        self.running_check(root)
        with unittest.mock.patch.object(fcntl, "flock") as flock:
            self.assertIsNotNone(fleet_delivery.working(root, "api", row()))
        flock.assert_not_called()


class Delivery(unittest.TestCase):
    """A message reaches an idle session after about two minutes unread; nothing else stops one."""

    def setUp(self) -> None:
        self.jobs = Path(tempfile.mkdtemp())
        self.root = make_root()
        self.ps = "claude --bg\n"
        self.lsof: str | None = ""

    def job_record(self, *, quiet: float, at: float, flight: dict | None) -> None:
        folder = self.jobs / SID[:8]
        folder.mkdir(exist_ok=True)
        (folder / "state.json").write_text(json.dumps({"inFlight": flight or {"tasks": 0, "queued": 0}}))
        os.utime(folder / "state.json", (at - quiet, at - quiet))

    def wake(self, *, age: float, to: str = "api", quiet: float | None = None, states: tuple = ("idle",),
             flight: dict | None = None, send: bool = True) -> tuple[str, int]:
        """The message is `age` seconds old and the job record unchanged for `quiet` of them when the watcher looks."""
        if send:
            bus.send((self.root, "web"), to, "hi")
        now = time.time() + age
        self.job_record(quiet=age if quiet is None else quiet, at=now, flight=flight)
        listed = [dict(row("idle"), name=f"sdlc/epic/{to}", pid=500)]
        seen = list(states)
        with unittest.mock.patch.dict(os.environ, {"SDLC_JOBS_DIR": str(self.jobs)}), \
                unittest.mock.patch.object(time, "time", return_value=now), \
                fleetpatch.patch("listed_sessions", return_value=listed), fleetpatch.patch("alive", return_value=True), \
                fleetpatch.patch("session_state", side_effect=lambda *_: seen.pop(0) if len(seen) > 1 else seen[0]), \
                fleetpatch.patch("probe", side_effect=lambda command: self.ps if command[0] == "ps" else self.lsof), \
                fleetpatch.patch("processes", return_value=[(1, 0, 0.0)]), fleetpatch.patch("wake_command", return_value="true"), \
                fleetpatch.patch("stop_and_wait", return_value=True) as stop, \
                fleetpatch.patch("resume_with", return_value="sent"):
            keys = [fleet_wakes.unread_key(self.root, to) or "unread:x"]
            return fleet_sessions.attempt_wake(self.root, to, "go", keys), stop.call_count

    def test_an_unread_message_resumes_an_idle_agent_after_two_minutes_and_once(self) -> None:
        self.assertEqual(self.wake(age=100), ("live", 0))
        self.assertEqual(self.wake(age=150, send=False), ("sent", 1))
        self.assertEqual(self.wake(age=1200, send=False), ("repeat", 0))

    def asked_ring(self, how: str) -> None:
        bus.send((self.root, "web"), "api", "hi")
        key = fleet_wakes.unread_key(self.root, "api")
        assert key is not None
        fleet_wakes.record(self.root, "api", [key], how)

    def test_a_ring_that_was_only_asked_for_is_not_a_delivery(self) -> None:
        self.asked_ring("asked")
        self.assertEqual(self.wake(age=60, send=False), ("pending", 0))
        self.assertEqual(self.wake(age=150, send=False), ("sent", 1))

    def test_a_ring_recorded_by_the_previous_version_still_runs_out(self) -> None:
        self.asked_ring("rung")
        self.assertEqual(self.wake(age=150, send=False), ("sent", 1))

    def test_the_orchestrator_where_the_owner_types_keeps_fifteen_minutes(self) -> None:
        self.assertEqual(self.wake(age=600, to=bus.ORCHESTRATOR), ("live", 0))
        self.assertEqual(self.wake(age=950, to=bus.ORCHESTRATOR, send=False), ("sent", 1))

    def test_unread_restart_seconds_in_fleet_json_wins_for_both(self) -> None:
        path = self.root / ".sdlc" / "fleet.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "unread_restart_seconds": 300}))
        for name in ("api", bus.ORCHESTRATOR):
            self.assertEqual(self.wake(age=200, to=name), ("live", 0), name)
            self.assertEqual(self.wake(age=350, to=name, send=False), ("sent", 1), name)

    def test_a_record_that_just_changed_means_a_turn_and_no_stop(self) -> None:
        self.assertEqual(self.wake(age=500, quiet=10), ("live", 0))

    def test_a_session_waiting_on_its_own_background_work_is_not_stopped(self) -> None:
        for flight in ({"tasks": 1, "queued": 0}, {"tasks": 0, "queued": 1}):
            self.assertEqual(self.wake(age=500, flight=flight), ("live", 0), flight)

    def test_a_schedule_is_not_work_and_any_other_kind_of_task_is(self) -> None:
        for flight in ({"tasks": 1, "queued": 1, "kinds": ["session_cron"]}, {"tasks": 2, "queued": 0, "kinds": ["session_cron", "local_bash"]},
                       {"tasks": 1, "queued": 0, "kinds": []}, {"tasks": 1, "queued": 0, "kinds": ["something_new"]}):
            self.assertEqual(self.wake(age=500, flight=flight), ("live", 0), flight)
        self.assertEqual(self.wake(age=500, flight={"tasks": 1, "queued": 0, "kinds": ["session_cron"]}), ("sent", 1))

    def test_a_lost_ring_to_a_session_that_is_never_stopped_is_asked_for_again(self) -> None:
        self.root = make_root({"message": "auto"})
        self.job_record(quiet=0, at=time.time(), flight=None)
        (self.jobs / SID[:8] / "state.json").write_text(json.dumps({"tempo": "idle"}))
        listed = [dict(row("busy"), pid=500)]
        bus.send((self.root, "web"), "api", "hi")
        start = time.time()

        def ring(after: float, state: str = "busy") -> bool:
            with unittest.mock.patch.dict(os.environ, {"SDLC_JOBS_DIR": str(self.jobs), "CLAUDECODE": "1"}), \
                    unittest.mock.patch.object(time, "time", return_value=start + after), \
                    fleetpatch.patch("session_state", return_value=state), fleetpatch.patch("session_id", return_value=SID):
                return fleet_wakes.ring(self.root, "api", listed) is not None

        self.assertEqual([ring(after) for after in (0, 130, 290, 310, 400, 620)], [True, False, False, True, False, True])
        self.assertFalse(ring(2000, "idle"), "the rule for an idle session stays: once per message")

    def test_a_session_whose_check_runs_is_not_stopped(self) -> None:
        slots = self.root / ".sdlc" / "slots"
        slots.mkdir(parents=True)
        (slots / "0.lock").write_text(json.dumps({"agent": "api", "pid": os.getpid()}))
        self.assertEqual(self.wake(age=500), ("live", 0))

    def test_an_attached_session_or_one_nobody_can_tell_about_is_not_stopped(self) -> None:
        for self.ps in (f"/usr/local/bin/claude attach {SID[:8]}\n", ""):
            self.assertEqual(self.wake(age=500), ("live", 0), self.ps)

    def test_a_turn_that_begins_before_the_stop_is_not_cut_off(self) -> None:
        self.assertEqual(self.wake(age=500, states=("idle", "busy")), ("live", 0))

    def test_a_check_nobody_can_ask_about_stops_nothing(self) -> None:
        lock = clone_of(self.root) / ".sdlc" / "check" / "running.lock"
        lock.parent.mkdir(parents=True)
        lock.touch()
        self.lsof = None
        self.assertEqual(self.wake(age=500), ("live", 0))

    def test_a_session_listed_busy_whose_turn_ended_is_rung_and_still_never_stopped(self) -> None:
        listed = [dict(row("busy"), pid=500)]
        self.root = make_root({"message": "auto"})
        for tempo, rung in (("active", False), ("idle", True)):
            bus.send((self.root, "web"), "api", tempo)
            folder = self.jobs / SID[:8]
            folder.mkdir(exist_ok=True)
            (folder / "state.json").write_text(json.dumps({"tempo": tempo}))
            with unittest.mock.patch.dict(os.environ, {"SDLC_JOBS_DIR": str(self.jobs), "CLAUDECODE": "1"}), \
                    fleetpatch.patch("session_state", return_value="busy"), fleetpatch.patch("session_id", return_value=SID):
                self.assertEqual(fleet_wakes.ring(self.root, "api", listed) is not None, rung, tempo)
        self.assertEqual(self.wake(age=500, states=("busy",), send=False), ("busy", 0))

    def test_busy_and_waiting_are_never_stopped(self) -> None:
        for state in ("busy", "stuck", "waiting"):
            self.assertEqual(self.wake(age=5000, states=(state,)), (state, 0))

NOW = 1_798_232_000.0  # 2026-12-25 21:53:20 in Paris
LIMIT = "You've hit your weekly limit \u00b7 resets 3am (Europe/Paris)"
RESET = 1_798_250_400.0  # 3am the next night


class Pause(unittest.TestCase):
    """A login or usage failure ends every turn: wakes stop, the owner hears it once, one session tries again."""

    def setUp(self) -> None:
        self.root = make_root()
        self.said: list[str] = []
        self.now = NOW

    def die(self, name: str = "api", error: str = "rate_limit", **extra) -> None:
        event = {"hook_event_name": "StopFailure", "error": error, "session_id": SID, **extra}
        env = {"SDLC_FLEET_ROOT": str(self.root), "SDLC_AGENT_NAME": name}
        with unittest.mock.patch.dict(os.environ, env), unittest.mock.patch.object(time, "time", return_value=self.now):
            events.lifecycle(event)

    def tick(self, after: float, *, quiet: float = 0, status: str = "idle", states: tuple = ("stopped",), answer: str = "sent") -> int:
        """The watcher looks `after` seconds past the start; how many sessions it resumed."""
        now = NOW + after
        listed = [dict(row(status), pid=500)]
        seen = list(states)
        with unittest.mock.patch.object(time, "time", return_value=now), fleetpatch.patch("quiet_seconds", return_value=quiet), \
                fleetpatch.patch("session_state", side_effect=lambda *_: seen.pop(0) if len(seen) > 1 else seen[0]), \
                fleetpatch.patch("session_id", return_value=SID), fleetpatch.patch("stop_and_wait", return_value=True), \
                fleetpatch.patch("processes", return_value=[(1, 0, 0.0)]), \
                fleetpatch.patch("probe", side_effect=lambda command: "claude\n" if command[0] == "ps" else ""), fleetpatch.patch("session_row", return_value=listed[0]), \
                fleetpatch.patch("confirm_gone", return_value=True), fleetpatch.patch("wake_command", return_value="true"), \
                fleetpatch.patch("resume_with", return_value=answer) as resume, fleetpatch.patch("active", return_value=["api"]), \
                fleetpatch.patch("log_for_owner", side_effect=lambda _root, text: self.said.append(text)):
            events.account_tick(self.root, listed)
        return resume.call_count

    def test_a_usage_limit_pauses_the_fleet_until_the_time_it_names_and_keeps_no_message(self) -> None:
        self.die(last_assistant_message=LIMIT)
        paused = events.paused(self.root)
        assert paused is not None
        self.assertEqual(paused["next"], RESET + 120)
        self.assertNotIn("weekly", (self.root / "orchestrator" / "pause.json").read_text())

    def test_a_server_error_or_a_helpers_death_pauses_nothing(self) -> None:
        self.die(error="server_error")
        self.die(agent_id="helper-1")
        self.assertIsNone(events.paused(self.root))

    def test_no_message_wakes_or_rings_anyone_while_paused(self) -> None:
        self.root = make_root({"message": "auto"})
        self.die()
        bus.send((self.root, "web"), "api", "hi")
        with fleetpatch.patch("session_state", return_value="stopped"), fleetpatch.patch("resume_with") as resume:
            self.assertEqual(fleet_sessions.attempt_wake(self.root, "api", "go", ["unread:1"]), "paused")
        resume.assert_not_called()
        with unittest.mock.patch.dict(os.environ, {"CLAUDECODE": "1"}), fleetpatch.patch("session_state", return_value="idle"):
            self.assertIsNone(fleet_wakes.ring(self.root, "api"))

    def test_the_owner_is_told_once_what_since_when_and_what_to_do(self) -> None:
        self.die(error="authentication_failed")
        for after in (60, 120, 180):
            self.assertEqual(self.tick(after), 0)
        self.assertEqual(len(self.said), 1)
        for part in ("login", time.strftime("%H:%M", time.localtime(NOW)), "/login"):
            self.assertIn(part, self.said[0])

    def test_one_session_tries_again_after_twelve_minutes_and_the_fleet_goes_on_when_it_works(self) -> None:
        self.die()
        self.die("orchestrator")
        self.assertEqual(self.tick(600), 0)
        self.assertEqual(self.tick(730), 1)
        self.assertEqual(self.tick(790), 0)  # the trial is still under way
        self.assertIsNotNone(events.paused(self.root))
        self.assertEqual(self.tick(900, quiet=10), 0)
        self.assertIsNone(events.paused(self.root))
        self.now = NOW + 1000
        self.die()
        self.tick(1100)
        self.assertEqual(len(self.said), 1, "a failure right after a recovery is the same outage")

    def test_a_trial_that_fails_keeps_the_pause_and_waits_again(self) -> None:
        self.die()
        self.assertEqual(self.tick(730), 1)
        self.now = NOW + 740
        self.die()
        self.assertEqual(self.tick(900, quiet=10), 0)
        self.assertIsNotNone(events.paused(self.root))
        self.assertEqual(self.tick(1500), 1)

    def test_a_death_from_a_session_that_is_not_the_fleets_pauses_nothing(self) -> None:
        self.die("nobody")
        self.die(session_id="s")
        (self.root / "orchestrator").mkdir(exist_ok=True)
        (self.root / "orchestrator" / "sessions.json").write_text(json.dumps({"api": "another-session"}))
        self.die()
        self.assertIsNone(events.paused(self.root))

    def test_a_named_time_just_passed_is_not_read_as_tomorrow(self) -> None:
        self.assertEqual(events.named_time(LIMIT, NOW), RESET)
        self.assertIsNone(events.named_time(LIMIT, RESET + 120))
        self.assertEqual(events.named_time(LIMIT, RESET + 5400), RESET + 86400)
        self.assertEqual(events.named_time("resets 12:30am (Europe/Paris)", NOW), RESET - 2.5 * 3600)
        for text in ("resets 3am (Nowhere/Town)", "resets tomorrow"):
            self.assertIsNone(events.named_time(text, NOW), text)

    def test_a_trial_that_is_busy_does_not_lift_the_pause_before_it_has_lasted(self) -> None:
        self.die()
        self.assertEqual(self.tick(730), 1)
        self.tick(800, status="busy")
        self.assertIsNotNone(events.paused(self.root))

    def test_a_failed_session_busy_well_after_its_failure_lifts_the_pause(self) -> None:
        self.die()
        self.tick(100, status="busy")
        self.assertIsNotNone(events.paused(self.root))
        self.tick(200, status="busy")
        self.assertIsNone(events.paused(self.root))

    def test_one_trial_stops_at_the_first_session_it_touched_whatever_came_of_it(self) -> None:
        self.die()
        self.die("orchestrator")
        self.assertEqual(self.tick(730, answer="failed"), 1)

    def test_a_session_that_cannot_resume_does_not_take_every_trial(self) -> None:
        self.die()
        self.die("orchestrator")
        self.tick(730, answer="failed")
        with fleetpatch.patch("log") as tried:
            self.tick(1500, answer="failed")
        self.assertEqual([c.args[1] for c in tried.call_args_list], ["orchestrator"])

    def test_two_sessions_that_cannot_resume_do_not_take_turns_for_ever(self) -> None:
        path = self.root / ".sdlc" / "fleet.json"
        spec = json.loads(path.read_text())
        spec["agents"].append({"name": "web", "repo": "git@github.com:o/web.git", "branch": "w"})
        path.write_text(json.dumps(spec))
        for name in ("api", "web", "orchestrator"):
            self.die(name)
        with fleetpatch.patch("log") as tried:
            for after in (730, 1500, 2300):
                self.tick(after, answer="failed")
        self.assertEqual([c.args[1] for c in tried.call_args_list], ["api", "web", "orchestrator"])

    def test_an_idle_session_is_only_tried_when_nothing_of_its_own_is_at_work(self) -> None:
        self.die()
        self.assertEqual(self.tick(730, states=("idle",), quiet=10), 0)
        self.assertEqual(self.tick(1500, states=("idle", "busy"), quiet=500), 0)
        self.assertEqual(self.tick(2300, states=("idle",), quiet=500), 1)

    def test_a_persons_wake_goes_through_a_pause_and_the_fleets_own_does_not(self) -> None:
        self.die()
        with fleetpatch.patch("session_state", return_value="stopped"), fleetpatch.patch("confirm_gone", return_value=True), \
                fleetpatch.patch("listed_sessions", return_value=[]), fleetpatch.patch("wake_command", return_value="true"), \
                fleetpatch.patch("resume_with", return_value="sent"):
            self.assertEqual(fleet_sessions.attempt_wake(self.root, "api", "go", ["unread:1"]), "paused")
            self.assertEqual(fleet_sessions.attempt_wake(self.root, "api", "go"), "sent")

    def test_another_kind_of_failure_after_a_recovery_is_told(self) -> None:
        self.die()
        self.tick(100)
        self.tick(200, status="busy")
        self.now = NOW + 300
        self.die(error="authentication_failed")
        self.tick(400)
        self.assertEqual(len(self.said), 2)

    def test_every_session_that_died_is_told_to_go_on_when_the_account_works_again(self) -> None:
        path = self.root / ".sdlc" / "fleet.json"
        spec = json.loads(path.read_text())
        spec["agents"] += [{"name": n, "repo": f"git@github.com:o/{n}.git", "branch": n} for n in ("web", "done-one")]
        path.write_text(json.dumps(spec))
        for name in ("api", "web", "done-one", "orchestrator"):
            self.die(name)
        self.assertEqual(self.tick(730), 1)  # api is the trial
        self.tick(900, quiet=10)
        self.assertIsNone(events.paused(self.root))
        told = {r["to"]: r["from"] for r in bus.all_messages(self.root) if "works again" in r["text"]}
        self.assertEqual(sorted(told), ["done-one", "orchestrator", "web"])
        self.assertNotEqual(told["orchestrator"], bus.ORCHESTRATOR)
        self.assertTrue(bus.waking(self.root, bus.ORCHESTRATOR))

    def test_a_session_already_busy_again_is_not_told(self) -> None:
        self.die()
        self.tick(200, status="busy")
        self.assertEqual([r for r in bus.all_messages(self.root) if "works again" in r["text"]], [])

    def test_the_status_page_shows_the_pause(self) -> None:
        self.die()
        page = unittest.mock.Mock(root=self.root, fleet=fleet.load_fleet(self.root))
        self.assertIn("paused", " ".join(fleet_status.health_lines(page)))


class QuietFleet(unittest.TestCase):
    """Work open and nothing happening is said once; nothing open is silence."""

    def setUp(self) -> None:
        self.root = make_root()
        self.said: list[str] = []
        clone_dir(self.root, "api")

    def tick(self, after: float, *, quiet: float | None, open_work: tuple = ("api",)) -> None:
        now = time.time() + after
        with unittest.mock.patch.object(time, "time", return_value=now), fleetpatch.patch("quiet_seconds", return_value=quiet), \
                fleetpatch.patch("active", return_value=list(open_work)), fleetpatch.patch("probe", return_value=""), \
                fleetpatch.patch("log_for_owner", side_effect=lambda _root, text: self.said.append(text)):
            fleet_delivery.quiet_tick(self.root, [dict(row("idle"))])

    def test_fifteen_quiet_minutes_with_open_work_are_told_once_with_the_reason(self) -> None:
        self.tick(1000, quiet=960)
        self.tick(1060, quiet=1020)
        self.assertEqual(len(self.said), 1)
        self.assertIn("api is not-started", self.said[0])

    def test_activity_starts_a_new_spell(self) -> None:
        self.tick(1000, quiet=960)
        self.tick(1100, quiet=5)
        self.tick(2100, quiet=960)
        self.assertEqual(len(self.said), 2)

    def test_nothing_open_or_something_recent_is_silence(self) -> None:
        self.tick(5000, quiet=4000, open_work=())
        bus.send((self.root, "web"), "api", "hi")
        self.tick(300, quiet=4000)
        self.assertEqual(self.said, [])


if __name__ == "__main__":
    unittest.main()
