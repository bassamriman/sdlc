"""Trust once per fleet: the owner trusts it, then the plugin marks the clones it makes. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import fleetpatch  # noqa: F401  (puts scripts/ on the path)
import fleet  # noqa: E402
import gates  # noqa: E402
import guard  # noqa: E402
import trust  # noqa: E402


class Fleet(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.root, self.source = self.home / "fleet", self.home / "source"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.source)], check=True)
        subprocess.run(["git", "-C", str(self.source), "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "one"], check=True)
        self.config = self.home / "config" / ".claude.json"
        self.config.parent.mkdir()
        self.config.write_text(json.dumps({"keep": 1, "projects": {"/elsewhere": {"history": []}}}))
        patcher = unittest.mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.config.parent)})
        patcher.start()
        os.environ.pop("SDLC_AGENT_WORKSPACE", None)
        self.addCleanup(patcher.stop)

    def init(self, *names: str, **extra) -> dict:
        agents = [{"name": n, "path": str(self.source), "branch": n} for n in names]
        (self.root / "fleet.json").write_text(json.dumps({"name": "e", "agents": agents, **extra}))
        return fleet.init(self.root / "fleet.json")

    def trusted(self) -> set:
        return {p for p, v in json.loads(self.config.read_text())["projects"].items() if v.get("hasTrustDialogAccepted")}

    def quiet(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with unittest.mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": str(self.root)}), redirect_stdout(out), redirect_stderr(out):
            return fleet.main(list(argv)), out.getvalue()


class TrustOnce(Fleet):
    def test_nothing_is_marked_before_the_owner_trusts_the_fleet(self) -> None:
        self.init("api")
        self.assertEqual(self.trusted(), set())

    def test_a_dry_run_lists_and_writes_nothing(self) -> None:
        self.init("api")
        code, out = self.quiet("trust")
        self.assertEqual((code, self.trusted()), (0, set()))
        self.assertIn(str(self.root / ".sdlc" / "repos"), out)  # the store is the key, not the working copy

    def test_trust_marks_existing_and_later_clones_and_keeps_everything_else(self) -> None:
        self.init("api")
        self.assertEqual(self.quiet("trust", "--run")[0], 0)
        self.assertTrue(trust.is_trusted(self.root / "api" / "source"))
        self.init("api", "web")
        self.assertTrue(trust.is_trusted(self.root / "web" / "source"))
        saved = json.loads(self.config.read_text())
        self.assertEqual((saved["keep"], saved["projects"]["/elsewhere"]), (1, {"history": []}))

    def test_the_gate_turned_off_never_writes_claudes_file(self) -> None:
        self.init("api", gates={"trust": "off"})
        before = self.config.read_text()
        self.assertEqual(self.quiet("trust", "--run")[0], 2)
        self.assertEqual(self.config.read_text(), before)

    def test_an_unreadable_claude_file_is_never_overwritten(self) -> None:
        self.init("api")
        self.config.write_text("{not json")
        code, out = self.quiet("trust", "--run")
        self.assertEqual((code, self.config.read_text()), (2, "{not json"))
        self.assertIn(str(self.config), out)

    def test_a_symlinked_claude_file_stays_a_link(self) -> None:
        real = self.home / "dotfiles.json"
        self.config.rename(real)
        self.config.symlink_to(real)
        trust.mark([self.source])
        self.assertTrue(self.config.is_symlink())
        self.assertIn(str(self.source), json.loads(real.read_text())["projects"])

    def test_a_plain_folder_inside_a_repository_does_not_trust_the_repository(self) -> None:
        inner = self.source / "plain"
        inner.mkdir()
        trust.mark([inner])
        self.assertEqual(self.trusted(), {str(inner)})

    def test_a_fleet_session_is_refused(self) -> None:
        self.init("api")
        with unittest.mock.patch.dict(os.environ, {"SDLC_AGENT_WORKSPACE": str(self.root / "api")}):
            self.assertEqual(self.quiet("trust", "--run")[0], 2)
        self.assertEqual(self.trusted(), set())

    def test_a_worktree_shares_its_main_repositorys_trust(self) -> None:
        tree = self.home / "tree"
        subprocess.run(["git", "-C", str(self.source), "worktree", "add", "-q", str(tree), "-b", "w"], check=True)
        trust.mark([self.source])
        self.assertIsNone(trust.refusal(self.root, tree))


class LaunchRefusesUntrusted(Fleet):
    def test_launch_reports_the_way_out_and_starts_nothing(self) -> None:
        self.init("api")
        with fleetpatch.patch("session_flags", return_value=""):
            code, out = self.quiet("launch", "api", "--run")
        self.assertEqual(code, 3)
        for part in (str(self.root / ".sdlc" / "repos"), "fleet.py trust --run"):
            self.assertIn(part, out)

    def test_orchestrate_does_not_record_an_untrusted_launch(self) -> None:
        self.init("api")
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(fleet.launch_new(self.root, ["api"], run=True), [])
        self.assertIn("fleet.py trust --run", err.getvalue())


class UntrustedIsNeverSilent(Fleet):
    def test_orchestrate_names_the_agent_and_tells_the_owner_once(self) -> None:
        self.init("api")
        with fleetpatch.patch("tell_owner") as told, fleetpatch.patch("start_watch"), fleetpatch.patch("listed_sessions", return_value=[]), \
                redirect_stderr(io.StringIO()):
            first = fleet.orchestrate(self.root, run=True)
            again = fleet.orchestrate(self.root, run=True)
        self.assertEqual((list(first["untrusted"]), list(again["untrusted"])), (["api"], ["api"]))
        self.assertEqual(told.call_count, 1)
        self.assertIn("fleet.py trust --run", told.call_args[0][1])

    def test_a_trusted_fleet_reports_none(self) -> None:
        self.init("api")
        self.quiet("trust", "--run")
        with fleetpatch.patch("tell_owner") as told:
            self.assertEqual(fleet.untrusted_agents(self.root, ["api"], run=True), {})
        told.assert_not_called()


class StoreWithWorktrees(Fleet):
    def test_trust_is_the_stores_and_settings_stay_in_each_worktree(self) -> None:
        (self.root / "api").mkdir()
        tree = self.root / "api" / "source"
        subprocess.run(["git", "-C", str(self.source), "worktree", "add", "-q", str(tree), "-b", "api"], check=True)
        self.assertEqual(trust.mark([tree]), [str(self.source)])
        self.assertIsNone(trust.refusal(self.root, tree))
        fleet.write_settings(self.root, {"name": "api", "path": str(self.source)}, {"name": "e", "agents": []})
        self.assertTrue((tree / ".claude" / "settings.local.json").exists())
        self.assertFalse((self.source / ".claude").exists())


class OnlyTheOwnerTrusts(unittest.TestCase):
    def test_trust_gate_is_ask_or_off_and_autopilot_leaves_it_ask(self) -> None:
        self.assertIn("trust=ask", gates.encode({"autopilot": True}))
        self.assertEqual(gates.parse("trust=off")["trust"], "off")
        self.assertEqual(gates.parse("trust=auto")["trust"], "ask")

    def confirmation(self, mode: str, env: dict) -> dict:
        out = io.StringIO()
        with unittest.mock.patch.dict(os.environ, {"SDLC_GATES": gates.encode({"autopilot": True}), **env}), \
                unittest.mock.patch.object(guard.notify, "gate_blocked"), redirect_stdout(out):
            os.environ.pop("SDLC_FLEET_ROOT", None)
            guard.confirmations("python3 /p/scripts/fleet.py trust --run", mode, os.getcwd())
        return json.loads(out.getvalue())["hookSpecificOutput"]

    def test_an_agent_running_trust_is_asked_even_in_autopilot(self) -> None:
        self.assertEqual(self.confirmation("default", {})["permissionDecision"], "ask")

    def test_an_unattended_session_is_denied_with_the_next_step(self) -> None:
        answer = self.confirmation("auto", {"SDLC_AGENT_WORKSPACE": "/w"})
        self.assertEqual(answer["permissionDecision"], "deny")
        self.assertIn("status blocked:trust", answer["permissionDecisionReason"])


if __name__ == "__main__":
    unittest.main()
