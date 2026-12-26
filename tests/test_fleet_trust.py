"""Trust once per fleet: the owner trusts it, then the plugin marks the clones it makes. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import fleetpatch  # noqa: F401  (puts scripts/ on the path)
import fleet  # noqa: E402
import fleet_store  # noqa: E402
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


class OwnFoldersOnly(Fleet):
    """What gets marked is a folder this fleet made, inside its root, on the owner's own yes."""

    def setUp(self) -> None:
        super().setUp()
        self.init("api")
        self.outside = self.home / "private"
        self.outside.mkdir()

    def run_trust(self) -> tuple[int, str]:
        return self.quiet("trust", "--run")

    def refused(self, code: int, out: str, folder: str) -> None:
        self.assertEqual(code, 1, out)
        self.assertIn(folder, out)
        self.assertIn("skipped", out)
        self.assertNotIn(str(self.outside), self.trusted())

    def test_a_link_that_leads_out_is_skipped_by_name(self) -> None:
        shutil.rmtree(self.root / "resources")
        (self.root / "resources").symlink_to(self.outside)
        self.refused(*self.run_trust(), "resources")
        self.assertTrue(trust.is_trusted(self.root / "api" / "source"), "the rest of the fleet is still trusted")

    def test_a_link_in_the_middle_of_the_path_is_skipped(self) -> None:
        shutil.rmtree(self.root / "api")
        (self.outside / "source").mkdir()
        (self.root / "api").symlink_to(self.outside)
        code, out = self.run_trust()
        self.assertEqual(code, 1, out)
        self.assertNotIn(str(self.outside / "source"), self.trusted())

    def test_a_git_file_that_points_out_is_skipped(self) -> None:
        other = self.outside / "other"
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        repo = self.root / "api" / "source"
        (repo / ".git").write_text(f"gitdir: {other / '.git'}\n")
        code, out = self.run_trust()
        self.assertEqual(code, 1, out)
        self.assertNotIn(str(other), self.trusted())

    def test_the_check_and_the_dry_run_name_what_would_be_skipped(self) -> None:
        shutil.rmtree(self.root / "resources")
        (self.root / "resources").symlink_to(self.outside)
        for argv in (("trust",), ("trust", "--check")):
            code, out = self.quiet(*argv)
            self.assertIn("skipped", out, argv)
        self.assertEqual(self.quiet("trust", "--check")[0], 1)

    def owner_said_yes(self) -> None:
        """As trust --run leaves it: the saved yes, and the orchestrator's folder marked in Claude Code's file."""
        trust.mark([self.root / "orchestrator"])
        trust.marker(self.root).write_text("{}")

    def new_clone_is_marked(self) -> bool:
        folder = self.root / "made"
        folder.mkdir(exist_ok=True)
        with redirect_stderr(io.StringIO()):
            trust.mark_new(self.root, fleet.load_fleet(self.root), folder)
        return str(folder) in self.trusted()

    def test_a_marker_that_is_a_link_marks_nothing(self) -> None:
        (self.home / "planted.json").write_text("{}")
        trust.marker(self.root).symlink_to(self.home / "planted.json")
        self.assertFalse(self.new_clone_is_marked())
        self.assertEqual(self.run_trust()[0], 2)
        self.assertEqual(self.trusted(), set())

    def test_a_state_folder_that_is_a_link_marks_nothing(self) -> None:
        (self.root / ".sdlc").rename(self.home / "state")
        (self.root / ".sdlc").symlink_to(self.home / "state")
        trust.marker(self.root).write_text("{}")
        self.assertFalse(self.new_clone_is_marked())

    def test_a_fleet_inside_another_fleets_folders_is_never_trusted(self) -> None:
        """Judged by where it lies on disk: a session may have cleared every variable."""
        for folder in ("worker", "orchestrator", "resources"):
            parent = self.home / f"outer-{folder}"
            (parent / ".sdlc").mkdir(parents=True)
            (parent / ".sdlc" / "fleet.json").write_text(json.dumps({"name": "o", "agents": [{"name": "worker"}]}))
            (parent / folder).mkdir(exist_ok=True)
            self.root = parent / folder / "fleet"
            self.root.mkdir()
            self.init("api")
            with self.subTest(folder=folder):
                self.assertEqual(self.run_trust()[0], 2)
                self.owner_said_yes()
                self.assertFalse(self.new_clone_is_marked())

    def test_a_root_inside_the_sessions_own_workspace_is_never_marked(self) -> None:
        self.owner_said_yes()
        with unittest.mock.patch.dict(os.environ, {"SDLC_AGENT_WORKSPACE": str(self.home)}):
            self.assertFalse(self.new_clone_is_marked())
        self.assertTrue(self.new_clone_is_marked())


class EveryFolderThePluginMakes(Fleet):
    def trusted_fleet(self, **extra) -> None:
        self.init("api", **extra)
        self.quiet("trust", "--run")

    def test_a_reference_clone_made_again_is_marked(self) -> None:
        self.trusted_fleet(workspace="clone")
        agent = {"name": "late", "path": str(self.source), "branch": "late"}
        (self.root / "late").mkdir()
        fleet_store.clone(self.root, agent, "main", "clone")
        self.assertTrue(trust.is_trusted(fleet.repo_dir(self.root, agent)))

    def test_a_store_made_outside_init_is_marked(self) -> None:
        self.trusted_fleet()
        other = self.home / "second"
        subprocess.run(["git", "clone", "-q", str(self.source), str(other)], check=True)
        agent = {"name": "late", "path": str(other), "branch": "late"}
        (self.root / "late").mkdir()
        fleet_store.clone(self.root, agent, "main")
        self.assertTrue(trust.is_trusted(fleet.repo_dir(self.root, agent)))


class GitThatDoesNotAnswer(Fleet):
    def silent(self):
        real = subprocess.run

        def run(command, *args, **kwargs):
            if "--git-common-dir" in command:
                self.assertIsNotNone(kwargs.get("timeout"), "git is never waited for without a limit")
                raise subprocess.TimeoutExpired(command, kwargs["timeout"])
            return real(command, *args, **kwargs)

        return unittest.mock.patch.object(trust.subprocess, "run", run)

    def test_no_answer_is_not_trusted_and_nothing_is_marked(self) -> None:
        self.init("api")
        self.quiet("trust", "--run")
        repo = self.root / "api" / "source"
        with self.silent():
            self.assertFalse(trust.is_trusted(repo))
            self.assertIn("not launched", trust.refusal(self.root, repo))
            self.assertEqual(fleet.untrusted_agents(self.root, ["api"], run=False), {"api": str(repo)})
            code, out = self.quiet("trust", "--run")
            self.assertEqual(code, 1, out)
            self.assertIn("did not answer", out)
            self.assertEqual(self.quiet("trust", "--check")[0], 1)


class SharedFile(Fleet):
    """Claude Code writes the same file: our part is small, checked, and never costs it a change."""

    def add(self, key: str) -> None:
        """Another program's change, written in place."""
        data = json.loads(self.config.read_text())
        data[key] = True
        self.config.write_text(json.dumps(data))

    def during_the_swap(self, before=None, after=None, times: int = 1):
        real, left = os.replace, [times]

        def replace(source, target):
            mine = Path(target) == self.config and left[0] > 0
            left[0] -= mine
            if mine and before:
                before()
            real(source, target)
            if mine and after:
                after()

        return unittest.mock.patch.object(trust.os, "replace", replace)

    def keeps(self, *keys: str) -> None:
        saved = json.loads(self.config.read_text())
        self.assertEqual([k for k in keys if k not in saved], [])
        self.assertTrue(saved["projects"][str(self.source)]["hasTrustDialogAccepted"])

    def test_a_change_made_while_we_prepared_ours_is_kept(self) -> None:
        real, once = tempfile.mkstemp, [True]

        def mkstemp(*args, **kwargs):
            if once and once.pop():
                self.add("theirs")
            return real(*args, **kwargs)

        with unittest.mock.patch.object(trust.tempfile, "mkstemp", mkstemp):
            trust.mark([self.source])
        self.keeps("keep", "theirs")

    def test_a_change_written_as_we_swapped_is_put_back(self) -> None:
        with self.during_the_swap(before=lambda: self.add("theirs")):
            trust.mark([self.source])
        self.keeps("keep", "theirs")

    def test_our_keys_written_over_are_added_again_on_top(self) -> None:
        theirs = json.dumps({"keep": 1, "theirs": True})
        with self.during_the_swap(after=lambda: self.config.write_text(theirs)):
            trust.mark([self.source])
        self.keeps("keep", "theirs")

    def test_a_file_that_never_settles_is_reported_and_left_to_its_owner(self) -> None:
        self.init("api")
        theirs = json.dumps({"keep": 2})
        with self.during_the_swap(after=lambda: self.config.write_text(theirs), times=100):
            code, out = self.quiet("trust", "--run")
        self.assertEqual((code, self.config.read_text()), (2, theirs))
        self.assertIn("nothing trusted", out)
        self.assertFalse(trust.marker(self.root).exists())
        self.assertEqual(list(self.config.parent.glob(".claude.json.*")), [], "no scratch file is left")


class OwnersOwnYes(Fleet):
    def test_a_saved_yes_the_owner_never_gave_marks_nothing(self) -> None:
        """The marker is a file in the fleet; the proof is in Claude Code's file, which no session may write."""
        self.init("api")
        trust.marker(self.root).write_text("{}")
        self.init("api", "web")
        self.assertEqual(self.trusted(), set())


class DamagedFile(SharedFile):
    def refused(self, code: int, out: str) -> None:
        self.assertEqual(code, 2, out)
        self.assertIn("nothing trusted", out)

    def test_an_empty_file_is_being_written_and_is_never_replaced(self) -> None:
        self.init("api")
        self.config.write_text("")
        self.refused(*self.quiet("trust", "--run"))
        self.assertEqual(self.config.read_text(), "")

    def test_a_file_emptied_as_we_swapped_is_reported(self) -> None:
        self.init("api")
        with self.during_the_swap(before=lambda: self.config.write_text("")):
            code, out = self.quiet("trust", "--run")
        self.assertEqual(code, 2, out)

    def test_a_second_change_after_one_we_replaced_is_reported_not_written_over(self) -> None:
        self.init("api")
        real, swapped = time.sleep, []

        def sleep(seconds: float) -> None:
            if swapped and seconds and "third" not in self.config.read_text():  # any earlier wait, such as git's, is not ours
                self.add("third")
            real(0)

        with self.during_the_swap(before=lambda: self.add("theirs"), after=lambda: swapped.append(True)), \
                unittest.mock.patch.object(trust.time, "sleep", sleep):
            code, out = self.quiet("trust", "--run")
        self.assertEqual(code, 2, out)
        self.assertIn("third", json.loads(self.config.read_text()))

    def test_a_change_replaced_while_putting_one_back_is_reported(self) -> None:
        self.init("api")
        names = iter(["first", "second"])
        with self.during_the_swap(before=lambda: self.add(next(names)), times=2):
            code, out = self.quiet("trust", "--run")
        self.assertEqual(code, 2, out)
        self.assertIn("may be lost", out)

    def test_a_change_still_owed_after_the_last_try_is_reported_as_lost(self) -> None:
        self.init("api")
        with unittest.mock.patch.object(trust, "TRIES", 1), self.during_the_swap(before=lambda: self.add("theirs")):
            code, out = self.quiet("trust", "--run")
        self.assertEqual(code, 2, out)
        self.assertIn("may be lost", out)

    def test_another_fleets_file_of_a_wrong_shape_refuses_and_never_crashes(self) -> None:
        parent = self.home / "outer"
        (parent / ".sdlc").mkdir(parents=True)
        self.root = parent / "sub" / "fleet"
        self.root.mkdir(parents=True)
        self.init("api")
        for agents in (None, ["x"], 3, [{"name": ["x"]}], [{}]):
            with self.subTest(agents=agents):
                (parent / ".sdlc" / "fleet.json").write_text(json.dumps({"name": "o", "agents": agents}))
                code, out = self.quiet("trust", "--run")
                self.assertEqual(code, 2, out)
                self.assertIn("nothing trusted", out)

    def test_a_shape_that_is_not_claude_codes_is_reported_not_raised(self) -> None:
        self.init("api")
        for text in ('{"projects": []}', '{"projects": null}', "[1]"):
            with self.subTest(text=text):
                self.config.write_text(text)
                self.refused(*self.quiet("trust", "--run"))
                self.assertEqual(self.config.read_text(), text)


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
