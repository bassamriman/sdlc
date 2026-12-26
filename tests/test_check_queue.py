"""The order of the fleet's check slots, with real processes. The order is read from what the waiters write, never from times."""
from __future__ import annotations

import fcntl
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import fleet_delivery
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


class Order(unittest.TestCase):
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

    def test_a_copy_that_knows_no_queue_never_shares_a_slot_and_nobody_waits_for_ever(self) -> None:
        holder = self.hold()
        old = self.process(OLD, str(self.slots / "0.lock"), str(self.log))
        new = [self.start("new1"), self.start("new2", "land")]
        holder.close()
        said = self.finish(old, *new)
        self.assertEqual(sorted(said), sorted(whole("old", "new1", "new2")))
        self.assertEqual(said, whole(*(line.split()[1] for line in said[::2])), "two ran at once")


if __name__ == "__main__":
    unittest.main()
