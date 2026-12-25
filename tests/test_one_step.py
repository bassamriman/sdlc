"""One step at a time, and gates that hold for every caller. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

# isort: off
import test_0hermetic  # noqa: F401  (a lone run of this module must not reach the real claude CLI)
from test_fleet_slices import clone_dir, fleet, make_root  # first: it puts scripts/ on the path

import bus
import fleet_single
import fleet_status
import fleet_status_waits
import fleet_wakes
import fleet_waves
import fleetpatch
from test_one_session import NEW, OLD, World, row
# isort: on

HERE = Path(__file__).resolve().parent

# a claude that is slow to list and slow to start; a start leaves a child running that holds whatever it was given
STUB = """#!/usr/bin/env python3
import json, os, subprocess, sys, time, uuid
state = os.environ["STUB_STATE"]
starting = "--bg" in sys.argv
time.sleep(1.0 if starting else 0.3)
if not starting:
    print(open(state).read() if os.path.exists(state) else "[]")
    sys.exit(0)
open(state + ".starts", "a").write("start\\n")
rows = json.loads(open(state).read()) if os.path.exists(state) else []
rows.append({"sessionId": str(uuid.uuid4()), "name": "sdlc/epic/api", "pid": int(os.environ["STUB_PID"]), "status": "busy", "startedAt": 1})
open(state, "w").write(json.dumps(rows))
child = subprocess.Popen(["sleep", "20"], close_fds=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
open(state + ".child", "a").write(str(child.pid) + "\\n")
"""

STEP = """import json, sys
from pathlib import Path
sys.path[:0] = sys.argv[2:4]
import fleet, fleetpatch
with fleetpatch.patch("start_watch"):
    fleet.trust.refusal = lambda *a, **k: None
    print(json.dumps(fleet.orchestrate(Path(sys.argv[1]), run=True, read=False), default=str))
"""


def setUpModule() -> None:
    scratch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()})
    scratch.start()
    unittest.addModuleCleanup(scratch.stop)


def configure(root: Path, **settings) -> None:
    path = root / ".sdlc" / "fleet.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **settings}))


@contextlib.contextmanager
def held_elsewhere(root: Path):
    """Another process holds the fleet's step lock for the length of the block."""
    hold = ("import sys, time\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[2])\nimport fleet_single\n"
            "with fleet_single.step(Path(sys.argv[1])) as mine:\n    print(mine, flush=True)\n    time.sleep(60)\n")
    proc = subprocess.Popen([sys.executable, "-c", hold, str(root), str(HERE.parent / "scripts")], stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == "True"
        yield proc
    finally:
        proc.kill()
        proc.wait()
        proc.stdout.close()


def end(steps: list, children: Path) -> None:
    """Stop what the two-process test started, also when it failed early."""
    for proc in steps:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    for pid in children.read_text().split() if children.exists() else []:
        subprocess.run(["kill", pid], check=False, capture_output=True)


class OneStep(unittest.TestCase):
    def test_two_processes_stepping_at_once_start_one_session(self) -> None:
        root = make_root()
        (root / "api" / "api").mkdir(parents=True)
        bin_dir = Path(tempfile.mkdtemp())
        (bin_dir / "claude").write_text(STUB)
        (bin_dir / "claude").chmod(0o755)
        state = bin_dir / "state"
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "STUB_STATE": str(state), "STUB_PID": str(os.getpid())}
        argv = [sys.executable, "-c", STEP, str(root), str(HERE.parent / "scripts"), str(HERE)]
        both = [subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        self.addCleanup(end, both, Path(f"{state}.child"))
        said = [p.communicate(timeout=90) for p in both]
        self.assertEqual([p.returncode for p in both], [0, 0], said)
        self.assertEqual(Path(f"{state}.starts").read_text().split(), ["start"], said)
        with fleet_single.step(root, wait=0) as mine:  # the session that stays running holds nothing
            self.assertTrue(mine)

    def test_a_held_step_reports_it_and_starts_and_wakes_nobody(self) -> None:
        root = make_root()
        configure(root, step_wait_seconds=0.2)
        world = World(root, [])
        bus.send((root, bus.ORCHESTRATOR), "api", "hello")
        with held_elsewhere(root), world.on(), fleetpatch.patch("wake_now") as wake, fleetpatch.patch("start_watch"):
            result = fleet.orchestrate(root, run=True)
        self.assertIn("another step", result["step_held"])
        self.assertEqual((result["launched_now"], result["woken"], world.ran), ([], [], []))
        wake.assert_not_called()

    def test_every_other_start_and_wake_waits_for_the_holder(self) -> None:
        root = make_root()
        configure(root, step_wait_seconds=0.2)
        world = World(root, [])
        with held_elsewhere(root), world.on(), fleetpatch.patch("start_watch"), fleetpatch.patch("sync"):
            code = fleet.launch(root, ["api", "--run"])
            again = fleet.relaunch(root, "api")
            up = fleet.up(root, run=True)
            woke = fleet.wake_now(root, "api", "go")
            new = fleet.launch_new(root, ["api"], run=True)
        self.assertEqual((code != 0, again != 0, up["orchestrator"], woke, new, world.starts()), (True, True, "step_held", False, [], 0))
        self.assertIn("another step is running", world.out.getvalue())

    def test_a_killed_holder_blocks_nobody(self) -> None:
        root = make_root()
        with held_elsewhere(root) as proc:
            proc.kill()
            proc.wait()
            with fleet_single.step(root, wait=0) as mine:
                self.assertTrue(mine)

    def test_the_same_process_takes_the_lock_again_without_waiting(self) -> None:
        root = make_root()
        with fleet_single.step(root) as first, fleet_single.step(root, wait=0) as second:
            self.assertEqual((first, second), (True, True))

    def test_the_watcher_keeps_a_change_it_could_not_step_on(self) -> None:
        root = make_root()
        with fleetpatch.patch("listed_sessions", return_value=[]), fleetpatch.patch("retry_owed"), \
                fleetpatch.patch("watch_step", return_value={"step_held": "another step"}), fleetpatch.patch("wake_now") as wake, \
                fleetpatch.patch("watch_signature", return_value="new|a=x|unread=0"):
            ticked = fleet.watch_tick(root, "old|a=x|unread=0", False)
        self.assertEqual(ticked, ("old|a=x|unread=0", True, False))
        wake.assert_not_called()
        self.assertEqual(bus.pending(root, bus.ORCHESTRATOR), [])


class JustStarted(unittest.TestCase):
    def refusal(self, root: Path, listing: list, after: float) -> str | None:
        with fleetpatch.patch("listing_or_none", return_value=listing), \
                unittest.mock.patch.object(fleet_single.time, "time", return_value=time.time() + after):
            return fleet_single.refuse_second(root, "api")

    def test_a_session_not_listed_yet_counts_as_live_for_a_bounded_time(self) -> None:
        root = make_root()
        fleet_single.record_started(root, "api")
        self.assertIn("may not be listed yet", self.refusal(root, [], 5))
        self.assertIsNone(self.refusal(root, [], fleet_single.LAUNCH_GRACE + 1))

    def test_one_that_is_listed_and_gone_may_be_started_again(self) -> None:
        root = make_root()
        fleet_single.record_started(root, "api")
        self.assertIsNone(self.refusal(root, [{**row(started=int(time.time() * 1000)), "pid": None}], 5))

    def test_the_dead_row_of_an_earlier_session_does_not_end_the_wait(self) -> None:
        root = make_root()
        fleet_single.record_started(root, "api")
        self.assertIn("may not be listed yet", self.refusal(root, [{**row(), "pid": None}], 5))

    def test_no_wake_resumes_an_earlier_session_while_the_new_one_is_not_listed(self) -> None:
        world = World(make_root(), [STOPPED])
        fleet_single.record_started(world.root, "api")
        with world.on():
            self.assertFalse(fleet.wake_now(world.root, "api", "go"))
        self.assertEqual(world.starts(), 0)

    def test_each_start_is_recorded_before_the_next_one_runs(self) -> None:
        root = make_root()
        configure(root, agents=[{"name": n, "repo": f"git@github.com:o/{n}.git", "branch": "f"} for n in ("api", "web")])

        def command(where, agent, spec):
            if agent["name"] == "web":
                raise RuntimeError("stop here")
            return "claude --bg x"

        with World(root, []).on(), fleetpatch.patch("launch_command", side_effect=command), self.assertRaises(RuntimeError):
            fleet.launch_new(root, ["api", "web"], run=True)
        self.assertEqual(fleet._load(fleet.launched_file(root), []), ["api"])

    def test_a_hung_start_by_hand_or_by_up_is_given_up_and_counted_as_started(self) -> None:
        def hang(command, *args, **kwargs):
            if "claude --bg" in str(command):
                self.assertTrue(kwargs.get("timeout"))
                raise subprocess.TimeoutExpired("claude", 1)
            return unittest.mock.Mock(returncode=0, stdout="", stderr="")

        for start in (lambda r: fleet.launch(r, ["api", "--run"]), lambda r: fleet.up(r, run=True)):
            world = World(make_root(), [])
            world.run = hang
            with world.on(), fleetpatch.patch("start_watch"), fleetpatch.patch("sync"):
                start(world.root)
            self.assertTrue(fleet._load(fleet.launched_file(world.root), []))

    def test_a_reset_agent_is_not_held_by_its_old_start(self) -> None:
        root = make_root()
        fleet_single.record_started(root, "api")
        fleet._store(fleet.launched_file(root), [])
        self.assertIsNone(self.refusal(root, [], 5))

    def test_a_new_start_forgets_the_session_it_replaces_so_no_wake_resumes_it(self) -> None:
        root = make_root()
        (root / "orchestrator").mkdir()
        fleet._store(fleet.sessions_file(root), {"api": OLD})
        fleet_single.record_started(root, "api")
        with fleetpatch.patch("listed_sessions", return_value=[]):
            self.assertEqual(fleet.session_state(root, "api"), "absent")

    def test_up_starts_no_second_orchestrator_that_is_not_listed_yet(self) -> None:
        world = World(make_root(), [])
        with world.on(), fleetpatch.patch("start_watch"), fleetpatch.patch("sync"), contextlib.redirect_stdout(io.StringIO()):
            fleet.up(world.root, run=True)
            world.listing = []
            second = fleet.up(world.root, run=True)
        self.assertEqual((world.starts(), second["orchestrator"]), (1, "refused"))


STOPPED = {**row(), "pid": None, "status": "idle"}


def fleet_root(**gates) -> Path:
    root = make_root(gates or None)
    (root / "orchestrator").mkdir()
    return root


def working(root: Path) -> None:
    (clone_dir(root) / "context.md").write_text("**Status**: in-progress\n")


def page(root: Path, listing: list) -> str:
    with unittest.mock.patch.object(fleet_status_waits, "listing_or_none", return_value=listing):
        assert fleet_status.write(root)
    return (root / "orchestrator" / "status.md").read_text().split("## Waits on you\n")[1].split("\n## ")[0].strip()


def set_gates(root: Path, **gates) -> None:
    configure(root, gates=gates)


class Gates(unittest.TestCase):
    def step(self, root: Path, listing: list) -> tuple:
        world = World(root, listing)
        with world.on(), fleetpatch.patch("start_watch"), fleetpatch.patch("sync"):
            return fleet.orchestrate(root, run=True, read=False), world

    def waiting(self, root: Path, listing: list, times: int = 1) -> tuple:
        with World(root, listing).on(), fleetpatch.patch("wake_now", return_value=True) as wake, fleetpatch.patch("log_for_owner") as alarm:
            for _ in range(times):
                woken = fleet.wake_waiting(root, fleet.waves(root), run=True)[0]
        return woken, wake, alarm

    def test_launch_ask_starts_nobody_and_the_page_gives_the_command(self) -> None:
        root = fleet_root(launch="ask")
        result, world = self.step(root, [])
        self.assertEqual((world.starts(), result["launched_now"], result["held_back"]), (0, [], ["fleet.py launch api --run"]))
        self.assertIn("`fleet.py launch api --run`", page(root, []))
        set_gates(root)
        self.assertEqual(page(root, []), "Nothing.")
        self.assertEqual(self.step(root, [])[0]["launched_now"], ["api"])

    def test_a_held_launch_leaves_the_page_once_it_was_started(self) -> None:
        root = fleet_root(launch="ask")
        self.step(root, [])
        fleet_single.record_started(root, "api")
        self.assertEqual(page(root, []), "Nothing.")

    def test_wake_ask_wakes_nobody_and_still_delivers_the_message(self) -> None:
        root = fleet_root(wake="ask")
        working(root)
        bus.send((root, bus.ORCHESTRATOR), "api", "hello")
        woken, wake, alarm = self.waiting(root, [STOPPED])
        self.assertEqual((woken, wake.call_count, alarm.call_count), ([], 0, 0))
        self.assertIn("hello", [m["text"] for m in bus.pending(root, "api")])
        self.assertIn("`fleet.py wake api --run`", page(root, [STOPPED]))
        self.assertEqual(page(root, [row()]), "Nothing.")  # someone woke it since
        set_gates(root)
        self.assertEqual(self.waiting(root, [STOPPED])[0], ["api"])

    def test_the_orchestrators_held_wake_alarms_the_owner_once(self) -> None:
        root = fleet_root(wake="ask")
        working(root)
        bus.send((root, "api"), bus.ORCHESTRATOR, "need a decision")
        stopped = {**STOPPED, "name": "sdlc/epic/orchestrator"}
        _, wake, alarm = self.waiting(root, [stopped, row()], times=3)
        self.assertEqual((wake.call_count, alarm.call_count, bus.unread_count(root, bus.ORCHESTRATOR)), (0, 1, 1))
        self.assertIn("fleet.py wake orchestrator --run", alarm.call_args.args[1])
        self.assertIn("`fleet.py wake orchestrator --run`", page(root, [stopped, row()]))

    def test_a_held_episode_alarms_once_and_a_new_one_alarms_again(self) -> None:
        root = fleet_root(wake="ask")
        stopped = [{**STOPPED, "name": "sdlc/epic/orchestrator"}]
        bus.send((root, "api"), bus.ORCHESTRATOR, "first")
        self.assertEqual(self.waiting(root, stopped)[2].call_count, 1)
        bus.send((root, "api"), bus.ORCHESTRATOR, "second")
        self.assertEqual(self.waiting(root, stopped)[2].call_count, 0)  # a later step, same episode
        bus.inbox(root, bus.ORCHESTRATOR)
        self.assertEqual(self.waiting(root, stopped)[2].call_count, 0)  # read: the episode is over
        bus.send((root, "api"), bus.ORCHESTRATOR, "third")
        self.assertEqual(self.waiting(root, stopped)[2].call_count, 1)

    def test_the_watcher_tick_wakes_no_orchestrator_under_ask(self) -> None:
        root = fleet_root(wake="ask")
        bus.send((root, "api"), bus.ORCHESTRATOR, "need a decision")
        with fleetpatch.patch("listed_sessions", return_value=[]), fleetpatch.patch("retry_owed"), fleetpatch.patch("watch_step", return_value={}), \
                fleetpatch.patch("wake_now") as wake, fleetpatch.patch("watch_signature", return_value="new|a=x|unread=1"):
            fleet.watch_tick(root, "old|a=x|unread=0", False)
        wake.assert_not_called()

    def test_a_rebase_order_is_sent_and_nobody_woken(self) -> None:
        root = fleet_root(wake="ask")
        with fleetpatch.patch("wake_now") as wake:
            self.assertEqual(fleet.order_rebase(root, [{"name": "api"}], "a" * 40, run=True), [])
        wake.assert_not_called()
        self.assertEqual(len(bus.pending(root, "api")), 1)

    def test_the_fleets_own_detached_wakes_are_held_and_a_typed_one_is_not(self) -> None:
        root = fleet_root(wake="ask")
        working(root)
        bus.send((root, bus.ORCHESTRATOR), "api", "hello")
        with World(root, [STOPPED]).on(), fleetpatch.patch("wake_now", return_value=True) as wake, fleetpatch.patch("sync"), \
                fleetpatch.patch("wake_command", return_value="claude --resume x"):
            fleet.wake(root, ["api", "--once", "--run"])
            self.assertEqual(fleet.wake_active(root, run=True)["woken"], [])
            wake.assert_not_called()
            fleet.wake(root, ["api", "--run"])
            fleet.fanout(root, "news", run=True)
        self.assertEqual(wake.call_count, 2)


class AfterReview(unittest.TestCase):
    def tick(self, root: Path) -> unittest.mock.MagicMock:
        with fleetpatch.patch("listed_sessions", return_value=[]), fleetpatch.patch("retry_owed"), fleetpatch.patch("watch_step", return_value={}) as stepped, \
                fleetpatch.patch("wake_now", return_value=False), fleetpatch.patch("watch_signature", return_value="same|a=x|unread=0"):
            fleet.watch_tick(root, "same|a=x|unread=0", False)
        return stepped

    def test_a_held_launch_runs_once_the_gate_is_auto_again(self) -> None:
        root = fleet_root(launch="ask")
        fleet_wakes.hold_back(root, "launch", ["api"])
        self.assertEqual(self.tick(root).call_count, 0)
        set_gates(root)
        self.assertEqual(self.tick(root).call_count, 1)

    def test_a_failed_listing_holds_and_alarms_nothing_new(self) -> None:
        root = fleet_root(wake="ask")
        bus.send((root, "api"), bus.ORCHESTRATOR, "x")
        fleet._store(fleet.sessions_file(root), {"orchestrator": OLD})
        world = World(root, None)
        with world.on(), fleetpatch.patch("log_for_owner") as alarm:
            fleet.wake_waiting(root, fleet.waves(root), run=True)
        self.assertEqual((alarm.call_count, fleet_wakes.held_back(root).get("wake", {})), (0, {}))

    def test_a_gate_set_while_a_step_runs_stops_the_wakes_still_to_come(self) -> None:
        root = fleet_root()
        working(root)
        bus.send((root, bus.ORCHESTRATOR), "api", "hello")
        with World(root, [STOPPED]).on(), fleetpatch.patch("wake_now") as wake:
            fleet_waves.answer(root, "api", "stopped", ["x"], "go", run=True, waiting=None)
            set_gates(root, wake="ask")
            fleet_waves.answer(root, "api", "stopped", ["x"], "go", run=True, waiting=None)
        self.assertEqual(wake.call_count, 1)

    def test_a_cleaned_away_agent_keeps_no_launch_note(self) -> None:
        root = fleet_root()
        fleet._store(fleet.launched_file(root), ["api"])
        fleet._store(root / "orchestrator" / "reaped.json", {"api": {"pr": None}})
        (root / "orchestrator" / "launch.refused").write_text("launch refused: no room")
        self.assertEqual(page(root, []), "Nothing.")

    def test_a_reset_whose_switch_hangs_stops_before_the_relaunch(self) -> None:
        root = fleet_root()
        clone_dir(root)

        def run(command, *args, **kwargs):
            if "switch" in command:
                raise subprocess.TimeoutExpired("git", 1)
            return unittest.mock.Mock(returncode=0, stdout="", stderr="")

        with World(root, []).on(), unittest.mock.patch.object(fleet.subprocess, "run", side_effect=run), \
                fleetpatch.patch("backup_work", return_value=None), self.assertRaises(SystemExit):
            fleet.reset(root, ["api", "--run"])


class AfterSecondReview(unittest.TestCase):
    def test_a_refused_second_launch_blocks_no_wake_of_the_running_session(self) -> None:
        root = fleet_root()
        hour_old = row(status="idle", started=int((time.time() - 3600) * 1000))
        with World(root, [hour_old]).on():
            self.assertIsNotNone(fleet_single.refuse_second(root, "api"))
            self.assertFalse(fleet_single.unlisted(root, "api"))

    def test_a_rename_right_after_a_start_still_wakes_the_session(self) -> None:
        root = fleet_root()
        fleet_single.record_started(root, "api")
        retitled = {**STOPPED, "name": "something else"}
        fleet._store(fleet.sessions_file(root), {"api": OLD})
        world = World(root, [retitled])

        def run(command, *args, **kwargs):
            world.ran.append(command)
            if "rm" in command:
                self.assertTrue(kwargs.get("timeout"))
                world.listing = [{**row(NEW), "name": "other"}]
            return unittest.mock.Mock(returncode=0, stdout="", stderr="")

        world.run = run
        with world.on(), fleetpatch.patch("wake_command", return_value="claude --resume x"):
            self.assertEqual(fleet.rename(root, ["api", "--run"]), 0)

    def test_a_gate_set_between_two_starts_leaves_the_rest_listed_as_held(self) -> None:
        root = fleet_root()
        configure(root, agents=[{"name": n, "repo": f"git@github.com:o/{n}.git", "branch": "f"} for n in ("api", "web")])
        world = World(root, [])

        def run(command, *args, **kwargs):
            if "--bg" in str(command):
                set_gates(root, launch="ask")
                configure(root, agents=json.loads((root / ".sdlc" / "fleet.json").read_text())["agents"])
            return unittest.mock.Mock(returncode=0, stdout="", stderr="")

        world.run = run
        with world.on():
            self.assertEqual(fleet.launch_new(root, ["api", "web"], run=True), ["api"])
        self.assertEqual(fleet_wakes.held_back(root)["launch"], ["web"])

    def test_a_reset_that_could_not_switch_leaves_the_agent_paused(self) -> None:
        root = fleet_root()
        clone_dir(root)

        def run(command, *args, **kwargs):
            if "switch" in command:
                raise subprocess.TimeoutExpired("git", 1)
            return unittest.mock.Mock(returncode=0, stdout="", stderr="")

        with World(root, []).on(), unittest.mock.patch.object(fleet.subprocess, "run", side_effect=run), \
                fleetpatch.patch("backup_work", return_value=None), self.assertRaises(SystemExit):
            fleet.reset(root, ["api", "--run"])
        self.assertIn("api", fleet.held(root))


class StillTrue(unittest.TestCase):
    def notes(self, root: Path) -> None:
        (root / "orchestrator" / "untrusted.json").write_text(json.dumps([str((root / "api" / "api").resolve())]))
        (root / "orchestrator" / "launch.refused").write_text("launch refused: no room")

    def test_launch_notes_go_once_nobody_waits_to_launch(self) -> None:
        root = fleet_root()
        self.notes(root)
        self.assertIn("untrusted folder", page(root, []))
        working(root)
        fleet_single.record_started(root, "api")
        self.assertEqual(page(root, [row()]), "Nothing.")

    def test_a_cap_refusal_goes_once_there_is_room(self) -> None:
        root = fleet_root()
        configure(root, limits={"free_gb": 0, "disk_gb": 100})
        (root / "orchestrator" / "launch.refused").write_text(
            "launch refused: the fleet uses 101 GB, its cap is limits.disk_gb=100; see what can be freed with fleet.py du, "
            "fleet.py cleanup and fleet.py sweep, then launch again")
        self.assertEqual(page(root, []), "Nothing.")


class Holding(unittest.TestCase):
    def test_reset_waits_for_a_step_and_stops_nothing(self) -> None:
        root = fleet_root()
        configure(root, step_wait_seconds=0.2)
        with held_elsewhere(root), World(root, []).on(), fleetpatch.patch("reset_run") as reset:
            self.assertNotEqual(fleet.reset(root, ["api", "--run"]), 0)
        reset.assert_not_called()

    def test_a_held_lock_refuses_a_rename_with_nothing_stopped(self) -> None:
        root = fleet_root()
        configure(root, step_wait_seconds=0.2)
        retitled = {**row(status="idle"), "name": "something else"}
        fleet._store(fleet.sessions_file(root), {"api": OLD})
        world = World(root, [retitled])
        with held_elsewhere(root), world.on(), fleetpatch.patch("stop_and_wait") as stopped:
            self.assertNotEqual(fleet.rename(root, ["api", "--run"]), 0)
        stopped.assert_not_called()
        self.assertEqual(world.ran, [])
        self.assertIn("nothing was renamed", world.out.getvalue())

    def test_a_launched_agent_that_is_gone_is_started_again_by_a_later_step(self) -> None:
        root = fleet_root()
        clone_dir(root)
        fleet._store(fleet.launched_file(root), ["api"])
        with World(root, [row(name="orchestrator")]).on():
            self.assertEqual(fleet.launch_new(root, ["api"], run=True), ["api"])


if __name__ == "__main__":
    unittest.main()
