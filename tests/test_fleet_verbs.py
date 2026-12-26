"""fleet.py tells the truth about its verbs. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fleet
import fleetpatch

# verb in the docstring -> what it must reach
REACHES = {"init": "init", "waves": "waves", "launch": "launch", "relaunch": "relaunch", "up": "up", "fanout": "fanout", "wake": "wake",
           "pause": "pause", "resume": "resume", "reset": "reset", "rename": "rename", "retire": "retire", "agents": "agents_table",
           "view": "view", "ide": "ide", "trust": None, "prune": "prune", "orchestrate": "orchestrate", "du": "du", "cleanup": "reap",
           "sweep": "sweep", "deps": "sync_deps", "land": "land", "standing": None, "sync": "sync", "watch": "watch",
           "status": "status_report", "ask": None, "answer": None, "plugin": None}


def documented() -> list[str]:
    listed = re.sub(r"<[^>]*>|\[[^\]]*\]", "", fleet.__doc__.split("CLI:", 1)[1])
    return [part.split()[0] for part in listed.strip().rstrip(".").split("|")]


class Verbs(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / ".sdlc").mkdir()
        agents = [{"name": "api", "repo": "git@github.com:o/api.git", "branch": "feat"}]
        (self.root / ".sdlc" / "fleet.json").write_text(json.dumps({"name": "e", "agents": agents}))
        patched = unittest.mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": str(self.root), "SDLC_DATA_DIR": str(self.root / "data")})
        patched.start()
        self.addCleanup(patched.stop)

    def main(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleet.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_a_misspelt_verb_exits_2_and_starts_nothing(self) -> None:
        with unittest.mock.patch("subprocess.run", side_effect=AssertionError("started something")), \
                unittest.mock.patch("subprocess.Popen", side_effect=AssertionError("started something")):
            for verb in ("statuss", "lauch", "--run"):
                code, out, err = self.main(verb, "api", "--run")
                self.assertEqual((code, out), (2, ""), verb)
                self.assertIn("land", err)
                self.assertIn("orchestrate", err)

    def test_status_and_no_verb_print_the_status(self) -> None:
        with fleetpatch.patch("status_report", return_value={"agents": "here"}):
            for argv in ((), ("status",)):
                code, out, _ = self.main(*argv)
                self.assertEqual((code, json.loads(out)), (0, {"agents": "here"}))

    def test_every_documented_verb_is_dispatched(self) -> None:
        self.assertEqual(sorted(documented()), sorted(REACHES))
        self.assertEqual(set(documented()) | {"fanout-wake"}, fleet.VERBS)  # fanout-wake is bus.py's own, not the user's
        for verb, name in REACHES.items():
            names = [n for n in REACHES.values() if n]
            with contextlib.ExitStack() as stack:
                mocks = {n: stack.enter_context(fleetpatch.patch(n, return_value={})) for n in names}
                mocks["trust"] = stack.enter_context(unittest.mock.patch("trust.command", return_value=0))
                mocks["plugin"] = stack.enter_context(unittest.mock.patch("plugin_update.command", return_value=0))
                mocks["standing"] = stack.enter_context(unittest.mock.patch("fleet_standing.cli", return_value=0))
                mocks["ask"] = mocks["answer"] = stack.enter_context(unittest.mock.patch("decisions.command", return_value=0))
                stack.enter_context(fleetpatch.patch("log_usage"))
                stack.enter_context(fleetpatch.patch("listed_sessions", return_value=[]))  # no real `claude` call
                if verb == "cleanup":
                    mocks["waves"].return_value = {"done": []}
                    stack.enter_context(fleetpatch.patch("load_fleet", return_value={"agents": []}))
                args = ["fleet.json"] if verb == "init" else ["api", "--run"] if verb == "relaunch" else []
                self.main(verb, *args)
                self.assertTrue(mocks[name or verb].called, verb)
                if verb != "status":
                    self.assertFalse(mocks["status_report"].called, verb)

    def test_relaunch_reaches_the_lifecycle_and_without_run_changes_nothing(self) -> None:
        with fleetpatch.patch("relaunch", return_value=0) as again:
            code, out, _ = self.main("relaunch", "api")
            self.assertEqual((code, again.called), (0, False))
            self.assertIn("would", out)
            self.assertEqual(self.main("relaunch", "api", "--run")[0], 0)
            again.assert_called_once_with(self.root, "api")
            self.assertEqual(self.main("relaunch", "--run")[0], 2)

    def test_status_owner_writes_and_prints_the_owners_page(self) -> None:
        def write(root: Path) -> None:
            (root / "orchestrator").mkdir(exist_ok=True)
            (root / "orchestrator" / "status.md").write_text("all is well\n")

        with unittest.mock.patch.dict(sys.modules, {"fleet_status": unittest.mock.Mock(write=write)}):
            self.assertEqual(self.main("status", "--owner"), (0, "all is well\n", ""))

    def test_status_owner_without_its_module_says_so_and_exits_2(self) -> None:
        with unittest.mock.patch.dict(sys.modules, {"fleet_status": None}):
            code, _, err = self.main("status", "--owner")
        self.assertEqual(code, 2)
        self.assertIn("fleet_status", err)


if __name__ == "__main__":
    unittest.main()
