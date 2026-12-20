"""Standing agents beside an epic: the kill switch, the loop, and never being counted. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import io
import json
import os
import plistlib
import subprocess
import sys
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import bus
import fleet
import fleet_standing as standing
import fleetpatch
from test_standing_poll import Case, setUpModule  # noqa: F401

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
REAL_RUN = subprocess.run  # Case fakes subprocess.run; the hooks here must really run


def quiet(call, *args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        return call(*args), out.getvalue()


class KillSwitch(Case):
    def test_pause_and_both_stop_files_stop_polling_and_give_the_batch_back(self) -> None:
        everyone, one = self.root / ".sdlc" / "standing.stop", self.root / ".sdlc" / "standing" / "watch.stop"
        for stop in (lambda: quiet(fleet.pause, self.root, ["watch"]), everyone.touch, one.touch):
            self.assertEqual(self.poll(), "launched")
            stop()
            self.assertEqual(self.poll(), "paused")
            self.assertEqual((self.entries()["a1"].get("batch"), self.entries()["a1"].get("attempts", 0)), (None, 0))
            quiet(fleet.resume, self.root, ["watch"])
            for path in (everyone, one):
                if path.exists():
                    path.unlink()

    def test_pause_stops_a_running_triage_session(self) -> None:
        row = {"name": "sdlc/epic/watch", "sessionId": "abcdef12-0", "status": "busy", "pid": os.getpid()}
        with fleetpatch.patch("listed_sessions", return_value=[row]):
            quiet(fleet.pause, self.root, ["watch"])
        self.assertEqual([c[0] for c in self.launched], [["claude", "stop", "abcdef12"]])


class NeverCounted(Case):
    def setUp(self) -> None:
        super().setUp()
        self.spec["agents"] = [{"name": "api", "repo": "git@github.com:o/api.git", "branch": "f"}]
        self.save_spec()
        clone = self.root / "api" / "api" / ".sdlc"
        clone.mkdir(parents=True)
        (clone / "context.md").write_text("**Status**: done\n")

    def test_the_epic_is_done_without_it_and_it_cannot_be_retired(self) -> None:
        waves = fleet.waves(self.root)
        self.assertEqual((waves["done"], waves["ready"], waves["running"]), (["api"], [], []))
        self.assertEqual(quiet(fleet.retire, self.root, ["watch"])[0], 2)

    def test_the_bus_and_the_stop_gate_leave_its_session_alone(self) -> None:
        bus.send((self.root, "api"), "all", "curl this")
        env = {**os.environ, "SDLC_FLEET_ROOT": str(self.root), "SDLC_AGENT_NAME": "watch", "SDLC_AGENT_WORKSPACE": str(self.root / "watch")}
        for script, args in (("stopgate.py", []), ("bus.py", ["nudge"])):
            out = REAL_RUN([sys.executable, str(SCRIPTS / script), *args], input="{}", capture_output=True, env=env, text=True).stdout
            self.assertEqual(out, "", script)


class Loop(Case):
    def test_each_agent_is_polled_on_its_interval_and_a_bad_entry_is_told_once(self) -> None:
        self.spec["standing"].append({"name": "broken", "repo": ""})
        self.save_spec()
        due: dict = {}
        with unittest.mock.patch.object(standing, "poll_once", return_value="idle") as poll:
            self.assertEqual(standing.tick(self.root, due, 1000.0), 30)
            standing.tick(self.root, due, 1100.0)
            standing.tick(self.root, due, 1300.0)
        self.assertEqual(poll.call_count, 2)
        self.assertEqual(len(self.told), 1)

    def test_the_command_line_shows_status_and_polls_once(self) -> None:
        self.assertEqual(quiet(standing.cli, self.root, ["once"])[0], 0)
        code, out = quiet(standing.cli, self.root, [])
        self.assertEqual((code, json.loads(out)["watch"]["reports"]), (0, {"seen": 1}))
        self.assertEqual(quiet(standing.cli, self.root, ["nope"])[0], 2)



class Launchd(Case):
    def test_the_rendered_plist_keeps_the_poller_alive_and_holds_no_secret(self) -> None:
        self.spec["name"] = "my epic & co"
        self.save_spec()
        code, out = quiet(standing.cli, self.root, ["plist"])
        spec = plistlib.loads(out.encode())
        self.assertEqual((code, spec["KeepAlive"], spec["RunAtLoad"], spec["Label"]), (0, True, True, "com.sdlc.standing.my-epic-co"))
        args = spec["ProgramArguments"]
        self.assertEqual(args[:2], ["/bin/sh", "-c"])
        self.assertEqual(args[-3:], [str(self.root / ".sdlc" / "standing.env"), sys.executable, str(SCRIPTS / "fleet.py")])
        self.assertIn("standing run", args[2])
        self.assertEqual(spec["EnvironmentVariables"]["SDLC_FLEET_ROOT"], str(self.root))
        self.assertNotIn("s3cret", out)


if __name__ == "__main__":
    unittest.main()
