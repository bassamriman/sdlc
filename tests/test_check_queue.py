"""The order of the fleet's check slots, with real processes. The order is read from what the waiters write, never from times."""
from __future__ import annotations

import fcntl
import json
import os
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import check
import fleet_delivery
import state as st
import test_leftovers

test_leftovers.claim()

# argv: log, name, kind, seconds after which a waiter that does not move is passed over ("" keeps the default)
WAITER = """
import sys
sys.path.insert(0, {scripts!r})
import check, land_tree
log, name, kind, stale = sys.argv[1:]
if stale:
    import check_queue
    check_queue.STALE_S = float(stale)
stack = {{"check": ["test"], "commands": {{"test": "true"}}}}
with (land_tree.slot(stack) if kind == "land" else check.check_slot(stack)):
    for word in ("start", "end"):
        with open(log, "a") as out:
            out.write(word + " " + name + "\\n")
"""

# what an older check.py does: try the slot's lock once a second, and nothing else
OLD = """
import fcntl, sys, time
lock, log = sys.argv[1:]
handle = open(lock, "a")
print("waiting", flush=True)
while True:
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        break
    except BlockingIOError:
        time.sleep(1)
for word in ("start", "end"):
    with open(log, "a") as out:
        out.write(word + " old\\n")
"""


def whole(*names: str) -> list[str]:
    """The log of these running one after the other, in this order."""
    return [f"{word} {name}" for name in names for word in ("start", "end")]


class Fleet(unittest.TestCase):
    """A fleet with one slot, and waiters in processes of their own."""

    def setUp(self) -> None:
        self.fleet = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.fleet, True)
        self.slots = self.fleet / ".sdlc" / "slots"
        self.slots.mkdir(parents=True)
        (self.fleet / ".sdlc" / "fleet.json").write_text(json.dumps({"check_slots": 1, "agents": []}))
        self.log = self.fleet / "log"
        self.log.touch()

    def hold(self):
        handle = (self.slots / "0.lock").open("a")
        self.addCleanup(handle.close)
        fcntl.flock(handle, fcntl.LOCK_EX)
        return handle

    def process(self, code: str, *args: str, env: dict | None = None) -> subprocess.Popen:
        proc = subprocess.Popen([sys.executable, "-c", code, *args], env=env, stdout=subprocess.PIPE, text=True)
        assert proc.stdout
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.assertTrue(select.select([proc.stdout], [], [], 60)[0], "a waiter never said it waits")
        return proc

    def start(self, name: str, kind: str = "check", stale: str = "") -> subprocess.Popen:
        """A waiter that has said it waits, so whoever starts after it is younger."""
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}, "SDLC_FLEET_ROOT": str(self.fleet),
               "SDLC_AGENT_NAME": name, "SDLC_DATA_DIR": str(self.fleet / "data")}
        proc = self.process(WAITER.format(scripts=str(SCRIPTS)), str(self.log), name, kind, stale, env=env)
        assert proc.stdout
        self.assertTrue(proc.stdout.readline().startswith("WAIT:"))
        return proc

    def finish(self, *procs: subprocess.Popen) -> list[str]:
        for proc in procs:
            proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0)
        return self.log.read_text().splitlines()


class Order(Fleet):
    def test_land_goes_first_then_the_longest_waiting_and_a_killed_waiter_blocks_nobody(self) -> None:
        holder = self.hold()
        oldest, killed, youngest = self.start("oldest"), self.start("killed"), self.start("youngest")
        first_land, second_land = self.start("land1", "land"), self.start("land2", "land")
        killed.kill()
        killed.wait()
        holder.close()
        said = self.finish(oldest, youngest, first_land, second_land)
        self.assertEqual(said, whole("land1", "land2", "oldest", "youngest"))
        self.assertEqual(sorted(p.name for p in self.slots.iterdir()), ["0.lock"], "no place outlives its waiter")

    def test_a_waiter_says_its_place_and_when_it_starts_and_the_watcher_can_read_it(self) -> None:
        holder = self.hold()
        first, second = self.start("first"), self.start("second")
        assert first.stdout and second.stdout
        self.assertEqual(first.stdout.readline(), "WAIT: place 1 in the queue, next to run\n")
        self.assertEqual(second.stdout.readline(), f"WAIT: place 2 in the queue, behind check of first (pid {first.pid})\n")
        self.assertTrue(fleet_delivery.holds_slot(self.fleet, "second"), "a waiting check is not a silent agent")
        holder.close()
        self.assertRegex(first.communicate(timeout=60)[0], r"^START: waited \d+s\n")
        self.assertRegex(second.communicate(timeout=60)[0], r"START: waited \d+s\n")

    def test_a_hung_waiter_is_passed_over_and_keeps_its_place_for_when_it_moves(self) -> None:
        holder = self.hold()
        hung = self.start("hung")
        os.kill(hung.pid, signal.SIGSTOP)
        behind = self.start("behind", stale="1")
        holder.close()
        self.assertEqual(self.finish(behind), whole("behind"))
        os.kill(hung.pid, signal.SIGCONT)
        self.assertEqual(self.finish(hung), whole("behind", "hung"))

    def test_a_stray_entry_in_the_slots_folder_stops_nobody(self) -> None:
        for name in ("wait-foo.lock", "wait-1-5-7 2.lock"):
            (self.slots / name).touch()
        (self.slots / "wait-0-1-1.lock").mkdir()
        os.mkfifo(self.slots / "wait-0-2-2.lock")
        holder = self.hold()
        waiter = self.start("one")
        holder.close()
        self.assertEqual(self.finish(waiter), whole("one"))

    def test_what_others_wrote_is_said_on_one_short_line(self) -> None:
        holder = self.hold()
        holder.write(json.dumps({"agent": "x\nland: green" + "y" * 500, "pid": "7\n", "since": 0}))
        holder.flush()
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}, "SDLC_FLEET_ROOT": str(self.fleet),
               "SDLC_DATA_DIR": str(self.fleet / "data")}
        waiter = self.process(WAITER.format(scripts=str(SCRIPTS)), str(self.log), "one", "check", "", env=env)
        assert waiter.stdout
        said = waiter.stdout.readline()
        self.assertLess(len(said), 200, said)
        self.assertTrue(waiter.stdout.readline().startswith("WAIT: place 1"), said)
        holder.close()

    def test_a_copy_that_knows_no_queue_never_shares_a_slot_and_nobody_waits_for_ever(self) -> None:
        holder = self.hold()
        old = self.process(OLD, str(self.slots / "0.lock"), str(self.log))
        new = [self.start("new1"), self.start("new2", "land")]
        holder.close()
        said = self.finish(old, *new)
        self.assertEqual(sorted(said), sorted(whole("old", "new1", "new2")))
        self.assertEqual(said, whole(*(line.split()[1] for line in said[::2])), "two ran at once")


class Clone(Fleet):
    """A second check of one clone: one runs or waits there, the other takes its answer or runs after it."""

    # says which run it is, then holds until the test lets it go; red when the tracked file says so
    STEP = "echo run >> .sdlc/runs; n=$(wc -l < .sdlc/runs); while [ ! -f .sdlc/go$((n)) ]; do sleep 0.05; done; echo saw $(cat value); test $(cat value) != red"

    def setUp(self) -> None:
        super().setUp()
        self.clone = self.fleet / "clone"
        (self.clone / ".sdlc").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.clone)], check=True)
        (self.clone / ".sdlc" / "stack.json").write_text(json.dumps({"check": ["test"], "commands": {"test": self.STEP}}))
        (self.clone / "value").write_text("one\n")

    def check(self) -> subprocess.Popen:
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}, "SDLC_FLEET_ROOT": str(self.fleet),
               "SDLC_AGENT_NAME": "api", "SDLC_DATA_DIR": str(self.fleet / "data")}
        proc = subprocess.Popen([sys.executable, str(SCRIPTS / "check.py")], cwd=self.clone, env=env, stdout=subprocess.PIPE, text=True)
        assert proc.stdout
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc

    def runs(self, count: int) -> None:
        log, until = self.clone / ".sdlc" / "runs", time.monotonic() + 60
        while len(log.read_text().split() if log.exists() else []) < count:
            self.assertLess(time.monotonic(), until, f"run {count} never started")
            time.sleep(0.05)

    def let_go(self, *numbers: int) -> None:
        for number in numbers:
            (self.clone / ".sdlc" / f"go{number}").touch()

    def pair(self) -> tuple[subprocess.Popen, subprocess.Popen]:
        """A running check and a second one that has said it waits for it."""
        first = self.check()
        self.addCleanup(self.let_go, 1, 2)  # a step outlives a killed check
        self.runs(1)
        second = self.check()
        assert second.stdout
        self.assertTrue(select.select([second.stdout], [], [], 60)[0], "the second check said nothing")
        self.assertRegex(second.stdout.readline(), rf"^WAIT: a check is running in this clone since \d\d:\d\d \(pid {first.pid}\)")
        self.assertEqual(sorted(p.name for p in self.slots.glob("wait-*")), [], "the second takes no place")
        return first, second

    def test_a_second_check_of_a_clone_takes_the_first_ones_answer(self) -> None:
        for value, code, word in (("one", 0, "GREEN"), ("red", 1, "FAIL test")):
            (self.clone / "value").write_text(value + "\n")
            (self.clone / ".sdlc" / "runs").unlink(missing_ok=True)
            for old in (self.clone / ".sdlc").glob("go*"):
                old.unlink()
            first, second = self.pair()
            self.let_go(1)
            first.communicate(timeout=60)
            out = second.communicate(timeout=60)[0]
            self.assertRegex(out, r"^result of the check that ran here since \d\d:\d\d\n")
            self.assertIn(word, out)
            self.assertEqual((first.returncode, second.returncode), (code, code), out)
            self.assertEqual((self.clone / ".sdlc" / "runs").read_text(), "run\n", "one run for both")

    def test_a_second_check_runs_itself_when_the_tree_changed(self) -> None:
        first, second = self.pair()
        (self.clone / "value").write_text("two\n")
        self.let_go(1, 2)
        first.communicate(timeout=60)
        out = second.communicate(timeout=60)[0]
        self.assertEqual((first.returncode, second.returncode), (1, 0), out)
        self.assertIn("GREEN", out)
        self.assertNotIn("result of the check", out)
        self.runs(2)

    def test_a_second_check_goes_on_at_once_when_the_first_is_killed(self) -> None:
        first, second = self.pair()
        first.kill()
        self.runs(2)
        self.let_go(1, 2)
        out = second.communicate(timeout=60)[0]
        self.assertEqual(second.returncode, 0, out)
        self.assertNotIn("result of the check", out)

    def test_a_second_check_that_must_run_keeps_the_time_it_arrived(self) -> None:
        first, second = self.pair()
        other, late = self.holding("other"), self.start("late")
        os.kill(second.pid, signal.SIGSTOP)  # until the other one has the slot the first frees
        (self.clone / "value").write_text("two\n")
        self.let_go(1, 2)
        first.communicate(timeout=60)
        assert other.stdout and second.stdout
        self.read_until(other, "START:", "the other waiter never got the slot")
        os.kill(second.pid, signal.SIGCONT)
        line = self.read_until(second, "place", "the second check never joined the queue")
        self.assertIn("place 1 in the queue", line, "it arrived before the waiter that joined while it was polite")
        other.kill()
        second.communicate(timeout=60)
        self.assertEqual(self.finish(late), whole("late"))
        self.assertEqual(second.returncode, 0)

    def read_until(self, proc: subprocess.Popen, word: str, failure: str) -> str:
        """The first line with `word`; a waiter that never says it is killed after a minute, which ends the reading."""
        assert proc.stdout
        timer = threading.Timer(60, proc.kill)
        timer.start()
        self.addCleanup(timer.cancel)
        while word not in (line := proc.stdout.readline()):
            self.assertTrue(line, failure)
        timer.cancel()
        return line

    def test_an_earlier_answer_is_taken_only_when_it_speaks_for_now(self) -> None:
        here = st.tree_hash(str(self.clone))
        definition = st.definition(self.clone)
        assert isinstance(definition, dict)
        red = {"code": 1, "failed": True, "definition": st.fingerprint(definition), "base": None, "tree": here, "arrived": 0, "finished": 20}
        self.assertTrue(check.speaks_for(self.clone, red, 10))
        for change in ({"definition": "other"}, {"base": "other"}, {"tree": "other"}, {"failed": False}, {"code": "1"}, {"code": 2},
                       {"finished": 5}, {"finished": None}, {"code": 0}):
            self.assertFalse(check.speaks_for(self.clone, {**red, **change}, 10), change)

    def test_a_check_run_by_a_step_waits_for_no_clone(self) -> None:
        first = self.check()
        self.addCleanup(self.let_go, 1, 2)
        self.runs(1)
        other = self.fleet / "other"
        (other / ".sdlc").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        nested = f"cd {shlex.quote(str(self.clone))} && {shlex.quote(sys.executable)} {shlex.quote(str(SCRIPTS / 'check.py'))}"
        (other / ".sdlc" / "stack.json").write_text(json.dumps({"check": ["test"], "commands": {"test": nested}, "timeout_s": 60}))
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}, "SDLC_DATA_DIR": str(self.fleet / "data")}
        outer = subprocess.Popen([sys.executable, str(SCRIPTS / "check.py")], cwd=other, env=env, stdout=subprocess.DEVNULL)
        self.addCleanup(outer.wait)
        self.addCleanup(outer.kill)
        self.runs(2)  # the step's own check of the busy clone runs beside it
        self.let_go(1, 2)
        self.assertEqual(outer.wait(timeout=60), 0)
        first.communicate(timeout=60)

    def holding(self, name: str) -> subprocess.Popen:
        """A waiter that keeps its slot until it is killed."""
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}, "SDLC_FLEET_ROOT": str(self.fleet),
               "SDLC_AGENT_NAME": name, "SDLC_DATA_DIR": str(self.fleet / "data")}
        proc = self.process(HOLDING.format(scripts=str(SCRIPTS)), env=env)
        assert proc.stdout
        self.assertTrue(proc.stdout.readline().startswith("WAIT:"))
        return proc


HOLDING = """
import sys, time
sys.path.insert(0, {scripts!r})
import check
with check.check_slot():
    time.sleep(600)
"""

if __name__ == "__main__":
    unittest.main()
