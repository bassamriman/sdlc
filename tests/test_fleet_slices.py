"""Fleet launch, status, bus and prompt behaviour. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import bus  # noqa: E402
import fleet  # noqa: E402
import fleetpatch  # noqa: E402


def make_root(gates=None) -> Path:
    root = Path(tempfile.mkdtemp()).resolve()
    (root / ".sdlc").mkdir()
    spec = {"name": "epic", "base": "main", "limits": {"free_gb": 0}, "agents": [{"name": "api", "repo": "git@github.com:o/api.git", "branch": "f"}]}
    if gates:
        spec["gates"] = gates
    (root / ".sdlc" / "fleet.json").write_text(json.dumps(spec))
    return root


def clone_dir(root: Path, name: str = "api") -> Path:
    d = root / name / name / ".sdlc"
    d.mkdir(parents=True, exist_ok=True)
    return d


def prompt_of(root: Path) -> str:
    f = fleet.load_fleet(root)
    return fleet.launch_command(root, f["agents"][0], f)


class WatchStart(unittest.TestCase):
    def test_folder_exists_before_the_watcher_starts(self) -> None:
        root = make_root()
        seen = []
        proc = unittest.mock.Mock(pid=4242)
        with unittest.mock.patch.object(fleet.subprocess, "Popen", side_effect=lambda *a, **k: seen.append((root / bus.ORCHESTRATOR).is_dir()) or proc):
            fleet.start_watch(root)
        self.assertEqual(seen, [True])
        self.assertEqual((root / bus.ORCHESTRATOR / "watch.pid").read_text(), "4242")

    def test_the_watcher_runs_fleet_py_not_the_module_that_starts_it(self) -> None:
        root = make_root()
        with unittest.mock.patch.object(fleet.subprocess, "Popen", return_value=unittest.mock.Mock(pid=1)) as popen:
            fleet.start_watch(root)
        argv = popen.call_args[0][0]
        self.assertEqual(Path(argv[1]).name, "fleet.py")
        self.assertEqual(argv[2], "watch")


class LaunchedRecord(unittest.TestCase):
    def launch(self, root, *, run, code):
        done = subprocess.CompletedProcess("x", code)
        with unittest.mock.patch.object(fleet.subprocess, "run", return_value=done), fleetpatch.patch("session_state", return_value="absent"), \
                fleetpatch.patch("listing_or_none", return_value=[]):
            return fleet.launch_new(root, ["api"], run=run)

    def recorded(self, root):
        return fleet._load(fleet.launched_file(root), [])

    def test_dry_run_and_failed_launch_record_nothing(self) -> None:
        root = make_root()
        self.launch(root, run=False, code=0)
        self.assertEqual(self.recorded(root), [])
        self.launch(root, run=True, code=1)
        self.assertEqual(self.recorded(root), [])

    def test_successful_launch_is_recorded(self) -> None:
        root = make_root()
        self.assertEqual(self.launch(root, run=True, code=0), ["api"])
        self.assertEqual(self.recorded(root), ["api"])

    def test_recorded_agent_with_no_session_and_not_started_is_relaunched(self) -> None:
        root = make_root()
        fleet._store(fleet.launched_file(root), ["api"])
        with fleetpatch.patch("listed_sessions", return_value=[{"sessionId": "x"}]):
            self.assertEqual(self.launch(root, run=True, code=0), ["api"])

    def test_a_just_launched_agent_is_not_relaunched_before_its_session_is_listed(self) -> None:
        root = make_root()
        self.launch(root, run=True, code=0)
        with fleetpatch.patch("listed_sessions", return_value=[{"sessionId": "x"}]):
            self.assertEqual(self.launch(root, run=True, code=0), [])

    def test_failed_session_listing_never_relaunches(self) -> None:
        root = make_root()
        fleet._store(fleet.launched_file(root), ["api"])
        with fleetpatch.patch("listed_sessions", return_value=[]):
            self.assertEqual(self.launch(root, run=True, code=0), [])

    def test_recorded_agent_with_a_session_is_left_alone(self) -> None:
        root = make_root()
        fleet._store(fleet.launched_file(root), ["api"])
        with fleetpatch.patch("listed_sessions", return_value=[{"sessionId": "x"}]), \
                fleetpatch.patch("session_state", return_value="idle"), unittest.mock.patch.object(fleet.subprocess, "run") as ran:
            self.assertEqual(fleet.launch_new(root, ["api"], run=True), [])
        ran.assert_not_called()

    def test_failed_relaunch_is_not_reported_and_not_recorded_twice(self) -> None:
        root = make_root()
        fleet._store(fleet.launched_file(root), ["api"])
        with fleetpatch.patch("listed_sessions", return_value=[{"sessionId": "x"}]):
            self.assertEqual(self.launch(root, run=True, code=1), [])

    def test_saved_in_progress_agent_with_no_session_is_not_relaunched(self) -> None:
        root = make_root()
        (clone_dir(root) / "context.md").write_text("**Status**: in-progress\n")
        fleet._store(fleet.launched_file(root), ["api"])
        with fleetpatch.patch("listed_sessions", return_value=[{"sessionId": "x"}]):
            self.assertEqual(self.launch(root, run=True, code=0), [])


class PrOpenFromState(unittest.TestCase):
    def status(self, context, pr="https://github.com/o/r/pull/3"):
        root = make_root()
        d = clone_dir(root)
        if context:
            (d / "context.md").write_text(f"**Status**: {context}\n")
        if pr:
            (d / "state.json").write_text(json.dumps({"pr_url": pr}))
        agent = fleet.load_fleet(root)["agents"][0]
        with fleetpatch.patch("merged_on_github", return_value=False):
            return fleet.read_status(root, agent)["status"]

    def test_pr_url_lifts_in_progress_and_not_started(self) -> None:
        self.assertEqual(self.status("in-progress"), "pr-open")
        self.assertEqual(self.status(None), "pr-open")

    def test_a_pr_already_recorded_merged_does_not_lift_working_agent(self) -> None:
        root = make_root()
        d = clone_dir(root)
        (d / "context.md").write_text("**Status**: in-progress\n")
        (d / "state.json").write_text(json.dumps({"pr_url": "https://github.com/o/r/pull/3"}))
        (d / "merged").write_text("https://github.com/o/r/pull/3")
        agent = fleet.load_fleet(root)["agents"][0]
        self.assertEqual(fleet.read_status(root, agent)["status"], "in-progress")

    def test_a_url_only_in_context_does_not_lift_in_progress(self) -> None:
        root = make_root()
        (clone_dir(root) / "context.md").write_text("**Status**: in-progress\nsee https://github.com/o/r/pull/9\n")
        agent = fleet.load_fleet(root)["agents"][0]
        self.assertEqual(fleet.read_status(root, agent)["status"], "in-progress")

    def test_an_older_merged_pr_does_not_block_the_lift_for_a_follow_up(self) -> None:
        root = make_root()
        d = clone_dir(root)
        (d / "state.json").write_text(json.dumps({"pr_url": "https://github.com/o/r/pull/7"}))
        (d / "merged").write_text("https://github.com/o/r/pull/3")
        agent = fleet.load_fleet(root)["agents"][0]
        with fleetpatch.patch("merged_on_github", return_value=False):
            self.assertEqual(fleet.read_status(root, agent)["status"], "pr-open")

    def test_a_lifted_pr_that_merged_reads_done(self) -> None:
        root = make_root()
        d = clone_dir(root)
        (d / "context.md").write_text("**Status**: in-progress\n")
        (d / "state.json").write_text(json.dumps({"pr_url": "https://github.com/o/r/pull/3"}))
        agent = fleet.load_fleet(root)["agents"][0]
        with fleetpatch.patch("merged_on_github", return_value=True):
            self.assertEqual(fleet.read_status(root, agent)["status"], "done")
            self.assertEqual(fleet.active(root), [])

    def test_blocked_done_and_no_pr_stay(self) -> None:
        self.assertEqual(self.status("blocked"), "blocked")
        self.assertEqual(self.status("done", pr=None), "done")
        self.assertEqual(self.status("in-progress", pr=None), "in-progress")


class NoDoorbell(unittest.TestCase):
    def test_send_output_has_no_sendmessage_calls(self) -> None:
        out = bus.sent(make_root(), "orchestrator", ["send", "api", "hi"])
        self.assertEqual(list(out), ["sent"])

    def test_docs_do_not_mention_doorbells(self) -> None:
        for rel in ("skills/orchestrate/SKILL.md", "skills/fleet/SKILL.md", "skills/fleet/references/fleet.md", "scripts/bus.py"):
            self.assertNotIn("doorbell", (ROOT / rel).read_text().lower(), rel)
        self.assertNotIn("SendMessage", (ROOT / "skills/orchestrate/SKILL.md").read_text())


class LaunchPrompt(unittest.TestCase):
    def test_first_launch_inits_without_rebase_and_without_inbox(self) -> None:
        text = prompt_of(make_root())
        self.assertIn("/sdlc:init", text)
        self.assertNotIn("/sdlc:rebase", text)
        self.assertNotIn("bus.py inbox", text)

    def test_base_moved_wake_still_rebases(self) -> None:
        self.assertIn("/sdlc:rebase", (Path(fleet.__file__).parent / "fleet_waves.py").read_text().split("def base_moved")[1].split("def orchestrate")[0])

    def test_no_explicit_inbox_instruction_in_scripts_or_init(self) -> None:
        for rel in ("scripts/bus.py", "skills/init/SKILL.md", *(f"scripts/{p.name}" for p in sorted((ROOT / "scripts").glob("fleet*.py")))):
            text = (ROOT / rel).read_text()
            self.assertNotIn("run bus.py inbox", text, rel)
            self.assertNotIn("(bus.py inbox)", text, rel)
        self.assertNotIn("bus.py", (ROOT / "skills/init/SKILL.md").read_text())

    def test_wrap_then_pr_open_in_both_push_modes(self) -> None:
        for gates in (None, {"push": "auto"}):
            text = prompt_of(make_root(gates=gates))
            self.assertLess(text.index("/sdlc:wrap"), text.index("/sdlc:pr open"), gates)
            self.assertIn("every slice", text)

    def test_prompt_wires_clarify_and_debug_in_both_push_modes(self) -> None:
        for gates in (None, {"push": "auto"}):
            text = prompt_of(make_root(gates=gates))
            self.assertIn("/sdlc:clarify", text, gates)
            self.assertIn("/sdlc:debug", text, gates)
            self.assertLess(text.index("/sdlc:orient"), text.index("/sdlc:clarify"), gates)


class Cli(unittest.TestCase):
    def run_cli(self, *args, cwd):
        return subprocess.run([sys.executable, str(ROOT / "scripts/fleet.py"), *args], cwd=cwd, text=True, capture_output=True,
                              env={"PATH": "/usr/bin:/bin", "HOME": str(cwd)})

    def test_init_help_and_bare_init_print_usage(self) -> None:
        cwd = Path(tempfile.mkdtemp())
        for args in (("init", "--help"), ("init",)):
            out = self.run_cli(*args, cwd=cwd)
            self.assertNotIn("Traceback", out.stderr)
            self.assertIn("usage", (out.stdout + out.stderr).lower())
        self.assertEqual(self.run_cli("init", "--help", cwd=cwd).returncode, 0)
        self.assertEqual(self.run_cli("init", cwd=cwd).returncode, 2)

    def test_up_with_a_bad_epic_name_is_refused(self) -> None:
        with self.assertRaises(SystemExit):
            fleet.bootstrap(Path(tempfile.mkdtemp()), "a/b")

    def test_up_name_names_the_epic(self) -> None:
        cwd = Path(tempfile.mkdtemp()).resolve()
        with fleetpatch.patch("init"):
            fleet.bootstrap(cwd, "my-epic")
        self.assertEqual(json.loads((cwd / "fleet.json").read_text())["name"], "my-epic")

    def test_orchestrate_skill_says_to_run_up(self) -> None:
        text = (ROOT / "skills/orchestrate/SKILL.md").read_text()
        self.assertIn("fleet.py up --run", text)
        self.assertLess(len(text.splitlines()), 30)


class FollowUpPr(unittest.TestCase):
    def test_merged_cache_counts_only_for_its_own_pr(self) -> None:
        root = make_root()
        d = clone_dir(root)
        agent = fleet.load_fleet(root)["agents"][0]
        repo = fleet.repo_dir(root, agent)
        (d / "merged").write_text("https://github.com/o/r/pull/5")
        with fleetpatch.patch("pr_merged_by_url", return_value=False) as asked:
            self.assertTrue(fleet.merged_on_github(repo, agent, "https://github.com/o/r/pull/5"))
            self.assertFalse(fleet.merged_on_github(repo, agent, "https://github.com/o/r/pull/7"))
        asked.assert_called_once_with(repo, "https://github.com/o/r/pull/7")


class SessionsById(unittest.TestCase):
    def test_status_prints_the_agent_beside_the_title_found_by_id(self) -> None:
        root = make_root()
        fleet._store(fleet.sessions_file(root), {"api": "abcdef123456"})
        rows = [{"sessionId": "abcdef123456", "name": "rebase-review-engine-contract"}]
        with fleetpatch.patch("listed_sessions", return_value=rows), fleetpatch.patch("session_id", return_value="abcdef123456"):
            agent = fleet.status_report(root)["agents"][0]
        self.assertEqual(agent["session"], {"id": "abcdef12", "title": "rebase-review-engine-contract", "agent": "api"})


class ContainsBase(unittest.TestCase):
    def check(self, *results):
        calls = iter(results)
        def fake(*a, **k):
            r = next(calls)
            if isinstance(r, Exception):
                raise r
            return subprocess.CompletedProcess(a, r)
        with unittest.mock.patch.object(fleet.subprocess, "run", side_effect=fake):
            return fleet.contains_base(Path("."), "main")

    def test_ancestor_check_decides_when_fetch_works(self) -> None:
        self.assertTrue(self.check(0, 0))
        self.assertFalse(self.check(0, 1))

    def test_unknown_is_not_reported_behind(self) -> None:
        self.assertTrue(self.check(1))
        self.assertTrue(self.check(subprocess.TimeoutExpired("git", 30)))
        self.assertTrue(self.check(OSError()))


class BehindBase(unittest.TestCase):
    def test_pr_open_agent_missing_the_base_is_reported(self) -> None:
        root = make_root()
        clone_dir(root)
        current = {"running": [{"name": "api", "status": "pr-open"}, {"name": "x", "status": "in-progress"}]}
        with fleetpatch.patch("contains_base", return_value=False):
            behind = fleet.behind_base(root, current)
        self.assertEqual(behind, [{"name": "api", "advice": "rebase and recheck before merge"}])
        with fleetpatch.patch("contains_base", return_value=True):
            self.assertEqual(fleet.behind_base(root, current), [])

    def test_fleet_doc_says_branch_protection_enforces_it(self) -> None:
        self.assertIn("require branches to be up to date", (ROOT / "skills/fleet/references/fleet.md").read_text())


if __name__ == "__main__":
    unittest.main()


class WatchSignatureUnread(unittest.TestCase):
    def test_an_unread_message_for_the_orchestrator_changes_the_signature_and_reading_it_settles(self) -> None:
        root = make_root()
        quiet = fleet.watch_signature(root)
        bus.send((root, "api"), bus.ORCHESTRATOR, "need a decision")
        waiting = fleet.watch_signature(root)
        self.assertNotEqual(quiet, waiting)
        self.assertEqual(waiting, fleet.watch_signature(root))  # unread alone does not make it move again
        bus.inbox(root, bus.ORCHESTRATOR)
        settled = fleet.watch_signature(root)
        self.assertEqual(settled, quiet)
        self.assertEqual(settled, fleet.watch_signature(root))

    def test_a_wake_that_had_no_effect_is_retried_until_the_message_is_read(self) -> None:
        root = make_root()
        woke = iter([False, False, True])
        calls = []
        def wake(*a, **k):
            calls.append(1)
            result = next(woke)
            if result:
                bus.inbox(root, bus.ORCHESTRATOR)
            return result
        sleeps = iter(range(5))
        def nap(_):
            tick = next(sleeps)
            if tick == 0:
                bus.send((root, "api"), bus.ORCHESTRATOR, "need a decision")  # arrives while the watcher sleeps
            if tick == 4:
                raise KeyboardInterrupt
        clock = types.SimpleNamespace(sleep=nap)  # the watcher's clock only: patching time.sleep also counted sleeps inside subprocess waits
        with fleetpatch.patch("wake_now", side_effect=wake), fleetpatch.patch("orchestrate", return_value={}), fleetpatch.patch("listed_sessions", return_value=[]), \
                unittest.mock.patch.object(sys.modules["fleet_watch"], "time", clock):
            with self.assertRaises(KeyboardInterrupt):
                fleet.watch(root)
        self.assertEqual(len(calls), 3)  # busy twice, woke once, then quiet: no loop


class SavedContextShape(unittest.TestCase):
    def test_save_and_orchestrate_step_6_say_one_fact_per_line(self) -> None:
        for skill in ("save", "orchestrate"):
            text = (ROOT / "skills" / skill / "SKILL.md").read_text()
            self.assertIn("one fact per line", text, skill)
            self.assertLess(len(text.splitlines()), 30, skill)
