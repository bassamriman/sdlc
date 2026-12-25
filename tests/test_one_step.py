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
from test_fleet_slices import fleet, make_root  # first: it puts scripts/ on the path

import bus
import fleet_single
import fleetpatch
from test_one_session import OLD, World, row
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
        said = [p.communicate(timeout=90) for p in both]
        self.addCleanup(lambda: [subprocess.run(["kill", pid], check=False, capture_output=True) for pid in Path(f"{state}.child").read_text().split()])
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
        self.assertIsNone(self.refusal(root, [{**row(), "pid": None}], 5))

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


if __name__ == "__main__":
    unittest.main()
