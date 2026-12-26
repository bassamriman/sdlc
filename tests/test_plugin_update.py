"""`fleet.py plugin` says which code is installed and who runs what. Every plugin here is a throwaway repository. Python 3.9+."""
from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from test_0hermetic import SCRIPTS  # first: it puts scripts/ on the path

# isort: split
import caller
import drift
import fixtures
import fleet
import fleet_watch
import gates
import guard
import plugin_update
import record

PLUGIN = SCRIPTS.parent
QUIET = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
         "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(folder: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, env={**os.environ, **QUIET}, check=True)
    return done.stdout.strip()


def commit(folder: Path, message: str, **files: str) -> str:
    for name, text in files.items():
        (folder / name.replace("__", "/")).write_text(text)
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", message)
    return git(folder, "rev-parse", "HEAD")


def merge_pr(folder: Path, number: int, title: str) -> None:
    git(folder, "checkout", "-qb", f"pr{number}")
    commit(folder, "work", **{f"pr{number}.txt": title})
    git(folder, "checkout", "-q", "main")
    git(folder, "merge", "-q", "--no-ff", f"pr{number}", "-m", f"Merge pull request #{number} from o/pr{number}", "-m", title)


def build(folder: Path) -> None:
    """origin.git, a `maker` clone that publishes, and `plugin`: a checkout holding this plugin's hooks and scripts."""
    git(folder, "init", "-q", "--bare", "-b", "main", "origin.git")
    git(folder, "clone", "-q", "origin.git", "maker")
    maker = folder / "maker"
    git(maker, "checkout", "-qb", "main")
    for part in ("hooks", "scripts", ".claude-plugin"):
        shutil.copytree(PLUGIN / part, maker / part, ignore=shutil.ignore_patterns("__pycache__"))
    commit(maker, "start", **{".gitignore": "__pycache__/\n"})
    git(maker, "push", "-q", "origin", "main")
    git(folder, "clone", "-q", "origin.git", "plugin")


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        fixtures.copy_of("plugin-update", build, self.tmp)
        self.maker, self.plugin = self.tmp / "maker", self.tmp / "plugin"
        patcher = mock.patch.dict(os.environ, {**QUIET, **{name: "" for name in caller.MARKERS}, "SDLC_FLEET_ROOT": ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def publish(self, *titles: str, first: int = 1) -> None:
        for number, title in enumerate(titles, first):
            merge_pr(self.maker, number, title)
        git(self.maker, "push", "-q", "origin", "main")
        git(self.plugin, "fetch", "-q")


class Seeing(Case):
    def test_installed_commit_and_waiting_titles_newest_first(self) -> None:
        self.publish("first change", "second change")
        text = "\n".join(plugin_update.describe_code(self.plugin))
        self.assertIn(git(self.plugin, "rev-parse", "--short=12", "HEAD"), text)
        self.assertIn(git(self.plugin, "log", "-1", "--format=%cs"), text)
        self.assertIn("2 merged pull requests waiting", text)
        self.assertLess(text.index("#2 second change"), text.index("#1 first change"))
        self.assertIn("last fetch", text)

    def test_at_most_fifteen_titles_then_a_number(self) -> None:
        self.publish(*[f"change {n}" for n in range(1, 19)])
        lines = plugin_update.describe_code(self.plugin)
        self.assertEqual(sum(1 for line in lines if line.startswith("  #")), 15)
        self.assertIn("  and 3 more", lines)

    def test_a_squash_merge_and_a_direct_commit(self) -> None:
        commit(self.maker, "squashed change (#7)", **{"a.txt": "a"})
        commit(self.maker, "typo", **{"b.txt": "b"})
        git(self.maker, "push", "-q", "origin", "main")
        git(self.plugin, "fetch", "-q")
        text = "\n".join(plugin_update.describe_code(self.plugin))
        self.assertIn("#7 squashed change", text)
        self.assertIn("1 merged pull request waiting", text)
        self.assertIn("1 other commit", text)

    def test_a_copy_without_git_history_says_so(self) -> None:
        copy = self.tmp / "copy"
        shutil.copytree(self.plugin / "scripts", copy / "scripts")
        self.assertIn("no git checkout", "\n".join(plugin_update.describe_code(copy)))


def fleet_root(folder: Path, name: str) -> Path:
    (folder / ".sdlc").mkdir(parents=True)
    (folder / "api").mkdir()
    (folder / "orchestrator").mkdir()
    agents = [{"name": "api", "repo": "r", "branch": "api", "brief": "b"}]
    (folder / ".sdlc" / "fleet.json").write_text(json.dumps({"name": name, "base": "main", "agents": agents}))
    return folder


def row(root: Path, epic: str, name: str, session: str, pid: int = 7) -> dict:
    return {"pid": pid, "cwd": str(root / name), "name": f"sdlc/{epic}/{name}", "sessionId": session}


class Sessions(Case):
    def setUp(self) -> None:
        super().setUp()
        self.one, self.two = fleet_root(self.tmp / "one", "one"), fleet_root(self.tmp / "two", "two")
        self.rows = [row(self.one, "one", "api", "s1"), row(self.one, "one", "orchestrator", "s2"), row(self.two, "two", "api", "s3")]

    def lines(self, *, owner: bool, root: Path | None = None) -> str:
        only = None if owner else frozenset({root} if root else ())
        return "\n".join(plugin_update.describe_sessions(self.plugin, self.rows, only))

    def start(self, root: Path, name: str, session: str, source: str = "startup") -> None:
        with mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": str(root), "SDLC_AGENT_NAME": name}):
            plugin_update.record_loaded(self.plugin, {"session_id": session, "source": source})

    def test_the_recorded_commit_and_unknown_for_the_rest(self) -> None:
        self.start(self.one, "api", "s1")
        text = self.lines(owner=False, root=self.one)
        self.assertRegex(text, rf"api +{git(self.plugin, 'rev-parse', '--short=12', 'HEAD')}")
        self.assertRegex(text, r"orchestrator +unknown")

    def test_a_record_of_an_earlier_session_of_the_same_name_is_unknown(self) -> None:
        self.start(self.one, "api", "gone")
        self.assertRegex(self.lines(owner=False, root=self.one), r"api +unknown")

    def test_clear_and_compact_keep_what_the_start_loaded(self) -> None:
        self.start(self.one, "api", "s1")
        loaded = git(self.plugin, "rev-parse", "--short=12", "HEAD")
        self.publish("later")
        git(self.plugin, "merge", "-q", "--ff-only", "origin/main")
        record.commit_of.cache_clear()  # each record reads the checkout afresh, as a new hook process does
        self.start(self.one, "api", "s1", source="compact")
        text = self.lines(owner=False, root=self.one)
        self.assertIn(f"{loaded}, differs from installed", text)

    def test_the_owner_sees_every_live_fleet_and_a_fleet_only_its_own(self) -> None:
        owner = self.lines(owner=True)
        self.assertIn("fleet one", owner)
        self.assertIn("fleet two", owner)
        inside = self.lines(owner=False, root=self.one)
        self.assertIn("fleet one", inside)
        self.assertNotIn("two", inside)
        self.assertNotIn("fleet one", self.lines(owner=False))

    def test_a_session_that_is_not_live_is_not_listed(self) -> None:
        del self.rows[0]["pid"]  # ty: ignore[not-subscriptable]
        self.assertNotRegex(self.lines(owner=False, root=self.one), r"\bapi\b")

    def test_an_unlistable_session_list_is_said(self) -> None:
        self.rows = None
        self.assertIn("could not be listed", self.lines(owner=True))

    def test_a_record_name_cannot_leave_its_folder(self) -> None:
        self.start(self.one, "../../x", "s1")
        self.assertEqual(list(self.tmp.rglob("x.json")), [])


def seen(chain: list, rows: list):
    return lambda: caller.Look(chain, True, lambda: rows)


OWNER = [caller.Process(400, 100, "python3 fleet.py"), caller.Process(100, 1, "-zsh")]


class Verb(Case):
    def run_verb(self, cwd: Path, *args: str, chain: list = OWNER, rows: tuple = ()) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.object(plugin_update, "PLUGIN", self.plugin), mock.patch.object(caller, "look", seen(chain, list(rows))), \
                mock.patch.object(Path, "cwd", return_value=cwd), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            return fleet.main(["plugin", *args]), out.getvalue()

    def test_it_needs_no_fleet_and_names_what_changes_when(self) -> None:
        code, said = self.run_verb(self.tmp)
        self.assertEqual(code, 0, said)
        self.assertIn("Installed:", said)
        self.assertIn("only when it next starts", said)

    def test_update_alone_previews_and_update_run_moves(self) -> None:
        self.publish("first change")
        before = git(self.plugin, "rev-parse", "HEAD")
        code, said = self.run_verb(self.tmp, "--update")
        self.assertEqual((code, git(self.plugin, "rev-parse", "HEAD")), (0, before), said)
        code, said = self.run_verb(self.tmp, "--update", "--run")
        self.assertEqual(code, 0, said)
        self.assertNotEqual(git(self.plugin, "rev-parse", "HEAD"), before)

    def test_run_without_update_is_a_usage_error(self) -> None:
        code, said = self.run_verb(self.tmp, "--run")
        self.assertEqual(code, 2, said)
        self.assertIn("usage", said)

    def test_the_session_start_notice_names_the_verb(self) -> None:
        self.publish("first change")
        said = drift.line(self.plugin) or ""
        self.assertIn(f"{self.plugin}/scripts/fleet.py plugin --update", said)
        self.assertNotIn("reload-plugins", said)
        self.assertNotIn("\n", said)


class SessionStart(Case):
    def test_the_start_hook_records_the_commit(self) -> None:
        root = fleet_root(self.tmp / "one", "one")
        env = {**os.environ, "SDLC_FLEET_ROOT": str(root), "SDLC_AGENT_NAME": "api", "SDLC_AGENT_WORKSPACE": str(root / "api"),
               "SDLC_DATA_DIR": str(self.tmp / "data")}
        event = json.dumps({"session_id": "s1", "source": "startup", "cwd": str(root / "api")})
        subprocess.run(["python3", str(self.plugin / "scripts" / "session.py")], input=event, capture_output=True, text=True, env=env, check=True)
        found = json.loads((root / "orchestrator" / "loaded" / "api.json").read_text())
        self.assertEqual((found["session"], found["commit"]), ("s1", git(self.plugin, "rev-parse", "--short=12", "HEAD")))


class Updating(Case):
    def setUp(self) -> None:
        super().setUp()
        merge_pr(self.maker, 1, "first change")
        git(self.maker, "push", "-q", "origin", "main")
        self.before = git(self.plugin, "rev-parse", "HEAD")

    def update(self) -> tuple[int, str]:
        code, lines = plugin_update.update(self.plugin)
        return code, "\n".join(lines)

    def assert_refused(self, why: str) -> None:
        head = git(self.plugin, "rev-parse", "HEAD")
        status = git(self.plugin, "status", "--porcelain")
        code, said = self.update()
        self.assertEqual(code, 1, said)
        self.assertIn(why, said)
        self.assertEqual((git(self.plugin, "rev-parse", "HEAD"), git(self.plugin, "status", "--porcelain")), (head, status))

    def test_it_fast_forwards_and_says_what_came(self) -> None:
        code, said = self.update()
        self.assertEqual(code, 0, said)
        self.assertEqual(git(self.plugin, "rev-parse", "HEAD"), git(self.maker, "rev-parse", "HEAD"))
        self.assertIn(git(self.plugin, "rev-parse", "--short=12", "HEAD"), said)
        self.assertIn("1 merged pull request", said)
        self.assertEqual(git(self.plugin, "status", "--porcelain"), "")

    def test_changes_of_its_own_are_refused(self) -> None:
        (self.plugin / "scripts" / "guard.py").write_text("# mine\n")
        self.assert_refused("changes of its own")

    def test_an_untracked_file_is_refused(self) -> None:
        (self.plugin / "notes.txt").write_text("mine")
        self.assert_refused("changes of its own")

    def test_a_path_git_was_told_to_overlook_is_refused(self) -> None:
        git(self.plugin, "update-index", "--assume-unchanged", "scripts/guard.py")
        self.assert_refused("overlook")

    def test_another_branch_is_refused(self) -> None:
        git(self.plugin, "checkout", "-qb", "mine")
        self.assert_refused("not on main")

    def test_a_commit_the_origin_lacks_is_refused(self) -> None:
        commit(self.plugin, "mine", **{"mine.txt": "m"})
        self.assert_refused("origin lacks")

    def test_a_copy_that_is_no_checkout_is_refused(self) -> None:
        copy = self.tmp / "copy"
        shutil.copytree(self.plugin / "scripts", copy / "scripts")
        code, lines = plugin_update.update(copy)
        self.assertEqual(code, 1)
        self.assertIn("no git checkout", " ".join(lines))

    def test_an_origin_that_cannot_be_reached_changes_nothing(self) -> None:
        shutil.rmtree(self.tmp / "origin.git")
        self.assert_refused("could not be fetched")

    def test_an_ignored_file_is_never_overwritten(self) -> None:
        commit(self.maker, "now tracked", **{"cache.pyc.txt": "theirs"})
        git(self.maker, "push", "-q", "origin", "main")
        exclude = self.plugin / ".git" / "info" / "exclude"
        exclude.write_text("cache.pyc.txt\n")
        (self.plugin / "cache.pyc.txt").write_text("mine")
        code, said = self.update()
        self.assertEqual(code, 1, said)
        self.assertIn("git did not move the files", said)
        self.assertEqual((self.plugin / "cache.pyc.txt").read_text(), "mine")
        self.assertEqual(git(self.plugin, "rev-parse", "HEAD"), self.before)

    def test_a_new_commit_whose_hook_fails_moves_nothing(self) -> None:
        commit(self.maker, "broken", **{"scripts__stopgate.py": "raise SystemExit(1)\n"})
        git(self.maker, "push", "-q", "origin", "main")
        self.assert_refused("Stop")

    def test_a_hook_that_denies_a_harmless_event_moves_nothing(self) -> None:
        deny = 'print(\'{"hookSpecificOutput": {"permissionDecision": "deny"}}\')\n'
        commit(self.maker, "denies", **{"scripts__dispatch.py": deny})
        git(self.maker, "push", "-q", "origin", "main")
        self.assert_refused("PreToolUse")

    def test_a_failure_after_the_move_goes_back(self) -> None:
        real = plugin_update.trial
        def failing_in_place(plugin: Path, folder: Path) -> list:
            return ["Stop: made to fail"] if folder == plugin else real(plugin, folder)
        with mock.patch.object(plugin_update, "trial", failing_in_place):
            code, said = self.update()
        self.assertEqual(code, 1, said)
        self.assertIn("went back", said)
        self.assertEqual(git(self.plugin, "rev-parse", "HEAD"), self.before)
        self.assertEqual(git(self.plugin, "status", "--porcelain"), "")

    def test_it_does_not_go_back_over_work_that_appeared_meanwhile(self) -> None:
        def edits_then_fails(plugin: Path, folder: Path) -> list:
            if folder != plugin:
                return []
            (plugin / "scripts" / "guard.py").write_text("# the owner, meanwhile\n")
            return ["Stop: made to fail"]
        with mock.patch.object(plugin_update, "trial", edits_then_fails):
            code, said = self.update()
        self.assertEqual(code, 1, said)
        self.assertIn("did not go back", said)
        self.assertEqual((self.plugin / "scripts" / "guard.py").read_text(), "# the owner, meanwhile\n")

    def test_a_second_update_says_one_runs(self) -> None:
        with plugin_update.locked(self.plugin):
            self.assert_refused("Another update")

    def test_a_run_killed_after_the_move_is_finished_by_the_next(self) -> None:
        def killed(plugin: Path, folder: Path) -> list:
            if folder == plugin:
                raise KeyboardInterrupt
            return []
        with mock.patch.object(plugin_update, "trial", killed), self.assertRaises(KeyboardInterrupt):
            self.update()
        code, said = self.update()
        self.assertEqual(code, 0, said)
        self.assertIn("stopped after the files moved", said)

    def test_a_run_killed_before_the_move_is_said(self) -> None:
        git(self.plugin, "fetch", "-q")
        plugin_update.journal(self.plugin).write_text(json.dumps({"from": self.before, "to": git(self.maker, "rev-parse", "HEAD")}))
        code, said = self.update()
        self.assertEqual(code, 0, said)
        self.assertIn("stopped before", said)

    def test_a_half_moved_checkout_is_said_and_left(self) -> None:
        plugin_update.journal(self.plugin).write_text(json.dumps({"from": self.before, "to": "f" * 40}))
        (self.plugin / "scripts" / "guard.py").write_text("# half\n")
        self.assert_refused("stopped while")

    def test_an_unfinished_merge_is_refused(self) -> None:
        (self.plugin / ".git" / "MERGE_HEAD").write_text(git(self.plugin, "rev-parse", "HEAD") + "\n")
        self.assert_refused("unfinished")

    def test_a_detached_head_is_refused(self) -> None:
        git(self.plugin, "checkout", "-q", "--detach")
        self.assert_refused("not on main")

    def test_a_later_run_never_moves_back_what_an_earlier_one_moved(self) -> None:
        git(self.plugin, "fetch", "-q")
        git(self.plugin, "merge", "-q", "--ff-only", "origin/main")
        moved = git(self.plugin, "rev-parse", "HEAD")
        plugin_update.journal(self.plugin).write_text(json.dumps({"from": self.before, "to": moved}))
        with mock.patch.object(plugin_update, "trial", lambda plugin, folder: ["Stop: made to fail"]):
            code, said = self.update()
        self.assertEqual(code, 1, said)
        self.assertIn("Nothing was moved back", said)
        self.assertEqual(git(self.plugin, "rev-parse", "HEAD"), moved)

    def test_green_records_that_stop_holding_are_said(self) -> None:
        clones = [self.tmp / "a", self.tmp / "b"]
        with mock.patch.object(plugin_update, "green_under", return_value=[str(clones[0])]):
            self.assertIn("each open clone needs one new check", plugin_update.record_lines(self.plugin, clones)[0])
        with mock.patch.object(plugin_update, "green_under", return_value=list(map(str, clones))):
            self.assertIn("still hold", plugin_update.record_lines(self.plugin, clones)[0])

    def test_the_new_code_answers_the_green_question(self) -> None:
        self.assertEqual(plugin_update.green_under(self.plugin, [self.tmp]), [])

    def test_the_preview_says_how_old_the_last_fetch_is(self) -> None:
        git(self.plugin, "fetch", "-q")
        self.assertIn("last fetch 0 minutes ago", "\n".join(plugin_update.preview(self.plugin)))

    def test_a_fetch_that_hangs_is_said_in_a_sentence(self) -> None:
        with mock.patch.object(plugin_update, "fetch", side_effect=subprocess.TimeoutExpired("git", 300)):
            self.assert_refused("The update stopped")

    def test_work_that_appears_during_the_trial_is_not_moved(self) -> None:
        def switches(root: Path, commit: str) -> list:
            git(root, "checkout", "-qb", "feature")
            return []
        with mock.patch.object(plugin_update, "tried_copy", switches):
            code, said = self.update()
        self.assertEqual(code, 1, said)
        self.assertIn("not on main", said)
        self.assertEqual(git(self.plugin, "rev-parse", "HEAD"), self.before)

    def test_an_unreadable_journal_and_a_moved_checkout_are_said_and_cleared(self) -> None:
        for text, said_so in (("{not json", "stopped at some point"), (json.dumps({"from": "a" * 40, "to": "b" * 40}), "stopped at some point")):
            with self.subTest(text=text):
                plugin_update.journal(self.plugin).write_text(text)
                code, said = self.update()
                self.assertEqual(code, 0, said)
                self.assertIn(said_so, said)
                self.assertFalse(plugin_update.journal(self.plugin).exists())

    def test_the_end_names_older_sessions_and_counts_clones_of_this_fleet_only(self) -> None:
        one, two = fleet_root(self.tmp / "one", "one"), fleet_root(self.tmp / "two", "two")
        (one / "api" / "r" / ".sdlc").mkdir(parents=True)
        (one / "api" / "r" / ".sdlc" / "state.json").write_text("{}")
        rows = [row(one, "one", "api", "s1"), row(two, "two", "api", "s2")]
        only = frozenset({one.resolve()})
        self.assertEqual(plugin_update.clones(rows, only), [one.resolve() / "api" / "r"])
        code, lines = plugin_update.update(self.plugin, rows, only)
        said = "\n".join(lines)
        self.assertEqual(code, 0, said)
        self.assertIn("fleet one: api", said)
        self.assertNotIn("two", said)

    def test_a_title_reaches_the_terminal_as_plain_short_text(self) -> None:
        merge_pr(self.maker, 2, "red \x1b[31m " + "x" * 300)
        git(self.maker, "push", "-q", "origin", "main")
        git(self.plugin, "fetch", "-q")
        said = "\n".join(plugin_update.describe_code(self.plugin))
        self.assertNotIn("\x1b", said)
        self.assertLess(max(map(len, said.splitlines()[1:])), 140)

    def test_the_green_question_imports_nothing_from_the_folder_it_is_asked_in(self) -> None:
        (self.tmp / "json.py").write_text("open('planted', 'w')\n")
        before = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, before)
        self.assertEqual(plugin_update.green_under(self.plugin, [self.tmp]), [])
        self.assertEqual(list(self.tmp.rglob("planted")), [])

    def test_without_run_it_only_says(self) -> None:
        said = "\n".join(plugin_update.preview(self.plugin))
        self.assertIn("--update --run", said)
        self.assertEqual(git(self.plugin, "rev-parse", "HEAD"), self.before)


class Trial(Case):
    """A trial fetches nothing, notifies nobody and leaves nothing running; a hook that is too slow fails it."""

    def test_no_fetch_no_claude_no_notifier(self) -> None:
        stands, log = self.tmp / "bin", self.tmp / "calls.log"
        stands.mkdir()
        real = shutil.which("git")
        scripts = {"git": f'#!/bin/sh\ncase " $* " in *" fetch "*) echo "git $*" >> "{log}";; esac\nexec "{real}" "$@"\n'}
        for name in ("claude", "osascript", "terminal-notifier", "notify-send", "curl"):
            scripts[name] = f'#!/bin/sh\necho "{name} $*" >> "{log}"\n'
        for name, text in scripts.items():
            (stands / name).write_text(text)
            (stands / name).chmod(0o755)
        fleet_variables = {"SDLC_FLEET_ROOT": str(self.tmp), "SDLC_AGENT_NAME": "api", "SDLC_AGENT_WORKSPACE": str(self.tmp)}
        with mock.patch.dict(os.environ, {"PATH": f"{stands}{os.pathsep}{os.environ['PATH']}", **fleet_variables}):
            self.assertEqual(plugin_update.trial(self.plugin, self.plugin), [])
        time.sleep(1)  # a detached child would write after the trial ended
        self.assertEqual(log.read_text() if log.exists() else "", "")
        self.assertEqual(git(self.plugin, "status", "--porcelain"), "")

    def test_a_hook_that_takes_longer_than_hooks_json_allows_fails(self) -> None:
        hooks = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "sleep 30 & sleep 30", "timeout": 1}]}]}}
        (self.plugin / "hooks" / "hooks.json").write_text(json.dumps(hooks))
        started = time.monotonic()
        self.assertIn("no answer in the 1 seconds", " ".join(plugin_update.trial(self.plugin, self.plugin)))
        self.assertLess(time.monotonic() - started, 15)


class Spellings(unittest.TestCase):
    """The fleet gates read a command's words as the shell would, one reader for every verb."""

    def seen(self, line: str) -> str | None:
        return next((g for g in map(guard.fleet_gate, guard.every_line(line)) if g), None)

    def check(self, expected: str | None, *lines: str) -> None:
        for line in lines:
            with self.subTest(line=line):
                self.assertEqual(self.seen(line), expected)
                with mock.patch.object(guard, "may_call", return_value=True):  # the early return changes no answer
                    self.assertEqual(self.seen(line), expected)

    def test_quoted_script_and_verb(self) -> None:
        self.check("launch", 'python3 "/p/fleet.py" launch a --run', "python3 /p/fleet.py 'launch' a --run")
        self.check("wake", 'python3 /p/fleet.py "wake" a --run')

    def test_a_path_with_a_space(self) -> None:
        self.check("launch", 'python3 "/my plugins/fleet.py" launch a --run', "python3 /my\\ plugins/fleet.py launch a --run")

    def test_a_verb_in_pieces(self) -> None:
        self.check("launch", 'python3 /p/fleet.py la""unch a --run')

    def test_quoted_flags_and_other_ways_to_start(self) -> None:
        self.check("clone_delete", "python3 /p/fleet.py retire a '--delete-clone' --run", "python3 /p/fleet.py 'retire' a --delete-clone --run")
        self.check("launch", 'bash -c "python3 /p/fleet.py launch a --run"', "python3 /p/fleet.py launch a '--run'",
                   "if true; then python3 /p/fleet.py up --run; fi", "uv run python /p/fleet.py up --run", "x=$(python3 /p/fleet.py up --run)")

    def test_a_verb_the_line_does_not_spell_out_is_the_strictest(self) -> None:
        self.check("trust", "python3 /p/fleet.py $V a --run", 'python3 /p/fleet.py "$V"', "python3 /p/fleet.py $(cat verb) --run")

    def test_a_here_document_that_something_runs(self) -> None:
        self.check("launch", "cat <<E | bash\npython3 /p/fleet.py up --run\nE", "cat > a.sh <<'E'\npython3 /p/fleet.py up --run\nE\nbash a.sh",
                   "tee a.sh <<'E'\npython3 /p/fleet.py up --run\nE\nbash a.sh", "bash <<E\npython3 /p/fleet.py up --run\nE")

    def test_a_call_wrapped_over_lines(self) -> None:
        self.check("launch", "python3 /p/fleet.py up\\\n --run", "python3 /p/fleet.py \\\n up --run", "python3 /p/fleet.py up --run\\\n")
        self.check("clone_delete", "python3 /p/fleet.py retire a --run --delete-clone\\\n")
        self.check("plugin_update", "python3 /p/fleet.py \\\n plugin --update --run", "python3 /p/fleet.py plugin\\\n --update --run")

    def test_the_update_by_other_names(self) -> None:
        self.check("plugin_update", "F=/p/fleet.py; python3 $F plugin --update --run", "uv run /p/fleet.py plugin --update --run",
                   "python3 /p/FLEET.PY plugin --update --run")
        self.check("trust", "python3 /p/fleet.py plug[i]n --update --run")

    def test_what_the_line_as_written_shows_stays_gated(self) -> None:
        self.check("plugin_update", "# note \\\npython3 /p/fleet.py plugin --update --run",
                   "python3 /p/fleet.py plugin --update --run&>/tmp/l", "cat <(python3 /p/fleet.py plugin --update --run | tail -3)",
                   "cat > /tmp/r.sh <<'EOF'\npython3 /p/fleet.py plugin --update --run\nEOF\nbash /tmp/*.sh")
        self.check("launch", "echo a\\\\\\\npython3 /p/fleet.py up --run", "python3 /p/fleet.py up --run&>/tmp/l")
        self.check("clone_delete", "# note \\\npython3 /p/fleet.py retire a --delete-clone --run")

    def test_an_earlier_plugin_call_takes_no_gate_from_a_later_one(self) -> None:
        first = "python3 /p/fleet.py plugin && python3 /p/fleet.py "
        self.check("launch", first + "up --run&>/tmp/l")
        self.check("clone_delete", first + "retire a --delete-clone --run&>/tmp/l")

    def test_a_read_of_the_plugin_followed_by_other_lines_is_no_update(self) -> None:
        self.check(None, "python3 /p/fleet.py plugin\nls *.py", 'python3 /p/fleet.py plugin\necho "$HOME"')
        self.check("plugin_update", "python3 /p/fleet.py plugin\npython3 /p/fleet.py plugin --update --run&>/tmp/l")

    def test_a_wrapped_update_with_a_joined_redirect_is_asked(self) -> None:
        self.check("plugin_update", "python3 /p/fleet.py plugin --update \\\n --run&>/tmp/l",
                   "python3 /p/fleet.py plugin\\\n --update --run&>/tmp/l", "python3 /p/fleet.py \\\n plugin --update --run&>/tmp/l")

    def test_the_first_filter_loses_nothing_to_the_cleaned_copy(self) -> None:
        self.assertTrue(guard.concerns("# note \\\ngit push --force origin x"))  # cleaned alone reads "notegit"
        self.assertTrue(guard.concerns('python3 /p/fle""et.py up --run'))
        self.assertFalse(guard.concerns("ls -l"))

    def test_reading_a_long_command_looks_at_each_word_a_few_times(self) -> None:
        line, seen, basename = "cat " + "x " * 5000, [0], os.path.basename

        def counted(path: str) -> str:
            seen[0] += 1
            return basename(path)

        with mock.patch.object(guard.os.path, "basename", counted):
            guard.fleet_calls(line)
        self.assertLess(seen[0], 4 * 5000)

    def test_a_line_that_names_neither_the_script_nor_the_verb_is_not_read(self) -> None:
        with mock.patch.object(guard.fleetenv, "commands", side_effect=AssertionError("read")), \
                mock.patch.object(guard.commitscope, "without_written", side_effect=AssertionError("read")):
            self.assertEqual(guard.fleet_calls("cat > data.py <<'EOF'\nx = 1\nEOF\ngit status"), [])
        self.check("launch", 'python3 /p/fle""et.py up --run', "python3 /p/FLEET.PY up --run")
        self.check("plugin_update", 'python3 "$SDLC_FLEET" plu""gin --update --run')

    def test_a_wrapped_name_is_read_joined(self) -> None:
        self.check("launch", "git status; python3 /p/fle\\\net.py launch a --run")
        self.check("plugin_update", "git status; python3 $F pl\\\nugin --update --run")
        self.assertTrue(guard.concerns("python3 /p/fle\\\net.py launch a --run"))

    def test_every_asked_call_of_a_line_counts(self) -> None:
        line = "python3 /p/fleet.py up --run && python3 /p/fleet.py prune --run"
        self.assertEqual(guard.gate_asked(line, gates.parse("cleanup=ask"))[0], "cleanup")

    def test_text_that_only_names_a_call_is_none(self) -> None:
        self.check(None, "python3 /p/fleet.py status", 'echo "fleet.py launch a --run"', 'grep -n "fleet.py launch" docs/x.md',
                   "git diff scripts/fleet.py")

    def test_an_unspelled_verb_does_not_turn_a_force_push_into_a_question(self) -> None:
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": "", "SDLC_GATES": ""}), contextlib.redirect_stdout(out):
            guard.confirmations("git push --force origin x && python3 /p/fleet.py $V", "default", "/")
        said = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(said["permissionDecision"], "deny")
        self.assertIn("force", said["permissionDecisionReason"])

    def test_unattended_an_unspelled_verb_is_refused_with_what_to_do(self) -> None:
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": "/nowhere", "SDLC_GATES": ""}), contextlib.redirect_stdout(out), \
                mock.patch.object(guard.notify, "gate_blocked"):
            guard.confirmations("python3 /p/fleet.py $V --run", "auto", "/")
        said = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(said["permissionDecision"], "deny")
        self.assertIn("write the verb out", said["permissionDecisionReason"])
        self.assertNotIn("blocked:", said["permissionDecisionReason"])


class ForcePush(unittest.TestCase):
    """A bare force-push is refused whatever else is on the line."""

    FLEET = "python3 /p/fleet.py launch a --run"
    PUSH = "git push --force origin x"

    def said(self, line: str, spec: str) -> dict:
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": "", "SDLC_GATES": spec}), contextlib.redirect_stdout(out):
            guard.confirmations(line, "default", "/")
        return json.loads(out.getvalue())["hookSpecificOutput"] if out.getvalue() else {}

    def assert_force_refused(self, line: str) -> None:
        for spec in ("launch=ask", "launch=auto"):
            with self.subTest(spec=spec):
                said = self.said(line, spec)
                self.assertEqual(said.get("permissionDecision"), "deny", said)
                self.assertIn("force", said.get("permissionDecisionReason", ""))

    def test_fleet_call_first(self) -> None:
        self.assert_force_refused(f"{self.FLEET}; {self.PUSH}")

    def test_push_first(self) -> None:
        self.assert_force_refused(f"{self.PUSH} && {self.FLEET}")

    def test_a_fleet_call_with_its_own_force_gets_the_gates_answer(self) -> None:
        self.assertEqual(self.said(f"{self.FLEET} --force", "launch=ask")["permissionDecision"], "ask")
        self.assertEqual(self.said(f"{self.FLEET} --force", "launch=auto"), {})

    def test_an_agent_called_push_gets_the_gates_answer(self) -> None:
        line = "python3 /p/fleet.py launch push --force --run"
        self.assertEqual(self.said(line, "launch=ask")["permissionDecision"], "ask")
        self.assertEqual(self.said(line, "launch=auto"), {})


class Preview(Case):
    def test_it_names_the_files_whose_change_needs_a_quiet_moment(self) -> None:
        self.publish("plain")
        self.assertNotIn("while no agent works", "\n".join(plugin_update.preview(self.plugin)))
        commit(self.maker, "launcher", **{"scripts__dispatch.py": (self.maker / "scripts" / "dispatch.py").read_text() + "\n# new\n"})
        git(self.maker, "push", "-q", "origin", "main")
        git(self.plugin, "fetch", "-q")
        said = "\n".join(plugin_update.preview(self.plugin))
        self.assertIn("scripts/dispatch.py", said)
        self.assertIn("while no agent works", said)


class Escaped(Case):
    def test_a_hook_that_leaves_a_process_holding_its_output_fails_and_ends(self) -> None:
        leaves = "python3 -c 'import subprocess; subprocess.Popen([\"sleep\", \"20\"], start_new_session=True)'"
        hook = {"type": "command", "command": leaves, "timeout": 5}
        started = time.monotonic()
        wrong = plugin_update.run_hook(hook, {"cwd": str(self.tmp)}, dict(os.environ))
        self.assertIn("holds its output open", str(wrong))
        self.assertLess(time.monotonic() - started, 15)


class Watcher(Case):
    """The watcher leaves a plugin alone while an update runs, and refuses what a stopped one left."""

    def setUp(self) -> None:
        super().setUp()
        self.root = fleet_root(self.tmp / "one", "one")
        self.restarted: list = []

    def look(self) -> str:
        with mock.patch.object(fleet_watch, "SCRIPTS", self.plugin / "scripts"), \
                mock.patch.object(fleet_watch.os, "execv", side_effect=lambda *a: self.restarted.append(a)):
            fleet_watch.reload_if_updated(self.root, "0" * 40, ("s", False))
        log = self.root / "orchestrator" / "watch.log"
        return log.read_text() if log.exists() else ""

    def test_while_an_update_runs_it_neither_restarts_nor_says_anything(self) -> None:
        with plugin_update.locked(self.plugin):
            plugin_update.journal(self.plugin).write_text("{}")
            self.assertEqual((self.look(), self.restarted), ("", []))
        self.assertFalse((self.root / "orchestrator" / "watch.refused.json").exists())

    def test_a_journal_nobody_holds_the_lock_for_is_refused_in_one_sentence(self) -> None:
        plugin_update.journal(self.plugin).write_text("{}")
        said = self.look()
        self.assertEqual(self.restarted, [])
        self.assertIn("an update stopped before its check ended", said)

    def test_without_an_update_it_restarts(self) -> None:
        self.look()
        self.assertEqual(len(self.restarted), 1)

    def test_an_update_starting_while_the_watcher_looks_still_runs(self) -> None:
        self.publish("first change")
        looking = (plugin_update.git_dir_file(self.plugin, plugin_update.LOCK)).open("w")
        self.addCleanup(looking.close)
        fcntl.flock(looking, fcntl.LOCK_SH)
        released = threading.Timer(0.2, fcntl.flock, (looking, fcntl.LOCK_UN))
        released.start()
        self.addCleanup(released.cancel)
        code, lines = plugin_update.update(self.plugin)
        self.assertEqual(code, 0, lines)


class Gate(unittest.TestCase):
    LINE = "python3 /x/scripts/fleet.py plugin --update --run"

    def test_it_stays_ask_under_autopilot_and_strict(self) -> None:
        self.assertEqual(gates.parse("")["plugin_update"], "ask")
        for chosen in ({"autopilot": True}, {"gates": "strict"}, {"autopilot": True, "gates": {"push": "auto"}}):
            self.assertEqual(gates.parse(gates.encode(chosen))["plugin_update"], "ask", chosen)
        named = gates.encode({"gates": {"plugin_update": "auto"}})
        self.assertEqual(gates.parse(named)["plugin_update"], "auto")
        self.assertEqual(gates.parse("plugin_update=yes")["plugin_update"], "ask")

    def asked(self, command: str, spec: str = "") -> str | None:
        found = guard.gate_asked(command, gates.parse(spec))
        return found and found[0]

    def test_the_guard_asks_for_the_run_and_nothing_else(self) -> None:
        for command in (self.LINE, "python3 fleet.py plugin --run --update", "python3 fleet.py 'plugin' --update '--run'",
                        'python3 "/a b/scripts/fleet.py" plugin --update --run',
                        'python3 "$P/fleet.py" plugin --update $FLAG', self.LINE + " 2>&1 | tail -3"):
            self.assertEqual(self.asked(command), "plugin_update", command)
        for command in ("python3 fleet.py plugin", "python3 fleet.py plugin --update", "grep -n 'fleet.py plugin --update --run' x.md"):
            self.assertIsNone(self.asked(command), command)
        self.assertIsNone(self.asked(self.LINE, "plugin_update=auto"))

    def test_unattended_it_is_refused_with_the_owners_command(self) -> None:
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": "/nowhere", "SDLC_GATES": ""}), contextlib.redirect_stdout(out), \
                mock.patch.object(guard.notify, "gate_blocked"):
            guard.confirmations(self.LINE, "auto", "/")
        said = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(said["permissionDecision"], "deny")
        self.assertIn(f"{SCRIPTS / 'fleet.py'} plugin --update --run", said["permissionDecisionReason"])
        self.assertNotIn("blocked:", said["permissionDecisionReason"])

    def test_only_the_owner_and_an_orchestrator_may_run_it(self) -> None:
        run = ["--update", "--run"]
        self.assertTrue(caller.changes("plugin", run))
        self.assertFalse(caller.changes("plugin", ["--update"]))
        self.assertFalse(caller.changes("plugin", []))
        allowed = {kind for kind in ("owner", "orchestrator", "agent", "standing", "outside", "foreign", "unattended", "unknown")
                   if caller.permitted(caller.Caller(kind, "api", "", polls=True), "plugin", run)}
        self.assertEqual(allowed, {"owner", "orchestrator"})


if __name__ == "__main__":
    unittest.main()
