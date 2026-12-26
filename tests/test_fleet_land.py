"""fleet.py land: a verdict on the tree the base would have after the merge. A local bare repository stands in for GitHub (git's
insteadOf), gh is patched. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
import unittest.mock
from pathlib import Path
from typing import Any, ClassVar

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import check_queue
import fixtures
import fleet_land
import fleetpatch
import land_tree

SLUG = "o/app"
GITHUB = f"git@github.com:{SLUG}.git"


def url_of(number: int = 1) -> str:
    return f"https://github.com/{SLUG}/pull/{number}"


def git(repo, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def build_origin(folder: Path, files: dict) -> None:
    """The bare repository GitHub would hold, and the work clone that has pushed `files` to its main."""
    origin, work = folder / "origin.git", folder / "work"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    for name, text in files.items():
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text(text)
    git(work, "add", "-A")
    git(work, "commit", "-qm", "base", "--allow-empty")
    git(work, "push", "-q", str(origin), "main:main")


class Land(unittest.TestCase):
    """origin is the bare repository GitHub would hold; work is where commits are made; root is the fleet."""

    definition: ClassVar[dict | None] = {"check": ["test"], "commands": {"test": 'test "$(cat value)" = "$(cat expected)"'}}

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.origin, self.work, self.root = self.tmp / "origin.git", self.tmp / "work", self.tmp / "fleet"
        (self.root / ".sdlc").mkdir(parents=True)
        config = self.tmp / "gitconfig"
        config.write_text(f'[url "{self.origin}"]\n\tinsteadOf = {GITHUB}\n')
        kept = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}
        patched = unittest.mock.patch.dict(os.environ, {**kept, "GIT_CONFIG_GLOBAL": str(config), "SDLC_DATA_DIR": str(self.tmp / "data")}, clear=True)
        patched.start()
        self.addCleanup(patched.stop)
        (self.tmp / "data").mkdir()
        (self.tmp / "data" / "telemetry.on").touch()
        fleet = {"name": "epic", "base": "main", "agents": [{"name": "a", "repo": GITHUB, "branch": "feat"}]}
        (self.root / ".sdlc" / "fleet.json").write_text(json.dumps(fleet))
        self.prs: dict = {}
        files = {"value": "1\n", "expected": "1\n", "tests/test_a.py": "a = 1\n"}
        if self.definition is not None:
            files["sdlc.check.json"] = json.dumps(self.definition)
        fixtures.copy_of(f"land {json.dumps(files)}", lambda folder: build_origin(folder, files), self.tmp)

    def commit(self, files: dict, message: str) -> str:
        for name, text in files.items():
            target = self.work / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if text is None:
                target.unlink()
            else:
                target.write_text(text)
        git(self.work, "add", "-A")
        git(self.work, "commit", "-qm", message, "--allow-empty")
        return git(self.work, "rev-parse", "HEAD")

    def main(self, files: dict) -> str:
        if (self.work / ".git" / "refs" / "heads" / "main").exists():
            git(self.work, "switch", "-q", "main")
        sha = self.commit(files, "base")
        git(self.work, "push", "-q", str(self.origin), "main:main")
        return sha

    def pull(self, number: int, files: dict, **answer) -> str:
        git(self.work, "switch", "-q", "-C", f"pr{number}", "main")
        head = self.commit(files, f"pr {number}")
        git(self.work, "push", "-q", "-f", str(self.origin), f"pr{number}:refs/pull/{number}/head")
        git(self.work, "switch", "-q", "main")
        self.prs[url_of(number)] = {"number": number, "headRefOid": head, "baseRefName": "main", "isDraft": False, "state": "OPEN",
                                    "mergeCommit": None, **answer}
        return head

    def gh(self, repo, *args: str) -> str:
        found = self.prs.get(args[2])
        return json.dumps(found) if found else ""

    def land(self, number: int = 1) -> tuple[int, str]:
        out = io.StringIO()
        with fleetpatch.patch("gh_out", self.gh), contextlib.redirect_stdout(out):
            code = fleet_land.land(self.root, [url_of(number)])
        return code, out.getvalue()

    def verdict(self, number: int = 1) -> Any:
        path = self.root / "orchestrator" / "land" / f"app-{number}.json"
        return json.loads(path.read_text()) if path.exists() else None

    def rows(self) -> list[dict]:
        log = self.tmp / "data" / "usage.jsonl"
        lines = log.read_text().splitlines() if log.exists() else []
        return [row for row in map(json.loads, lines) if row["kind"] == "land"]


class Verdict(Land):
    def test_a_green_pull_request_gets_a_green_verdict_and_one_row(self) -> None:
        head = self.pull(1, {"new.txt": "x\n"})
        code, out = self.land()
        self.assertEqual(code, 0, out)
        verdict = self.verdict()
        self.assertEqual((verdict["green"], verdict["tested"], verdict["head"], verdict["holds"]), (True, True, head, []))
        self.assertEqual([(s["step"], s["verdict"]) for s in verdict["steps"]], [("test", "pass")])
        self.assertEqual(verdict["base"], git(self.work, "rev-parse", "main"))
        self.assertLessEqual(len(out.splitlines()), 6, out)
        row, = self.rows()
        self.assertEqual((row["tree"], row["green"]), (verdict["tree"], True))
        self.assertNotIn("new.txt", json.dumps(row))
        self.assertEqual(git(self.root / "orchestrator" / "land" / "app", "for-each-ref", "refs/land"), "", "fetched refs are removed")

    def waited_for(self, lock: Path) -> str:
        """land while this test holds `lock`, which it lets go once land has looked and gone to sleep."""
        lock.parent.mkdir(parents=True, exist_ok=True)
        os.environ["SDLC_FLEET_ROOT"] = str(self.root)
        fleet = json.loads((self.root / ".sdlc" / "fleet.json").read_text())
        (self.root / ".sdlc" / "fleet.json").write_text(json.dumps({**fleet, "check_slots": 1}))
        handle, sleep = lock.open("a"), time.sleep
        self.addCleanup(handle.close)
        fcntl.flock(handle, fcntl.LOCK_EX)

        def release(seconds: float) -> None:
            handle.close()
            sleep(seconds)

        clock = types.SimpleNamespace(**{name: getattr(time, name) for name in ("monotonic", "time", "time_ns", "localtime", "strftime")}, sleep=release)
        with unittest.mock.patch.object(check_queue, "time", clock):  # its name, not the module: subprocess sleeps too
            code, out = self.land()
        self.assertEqual(code, 0, out)
        return out

    def test_land_says_it_waits_and_how_long(self) -> None:
        self.pull(1, {"new.txt": "x\n"})
        out = self.waited_for(self.root / ".sdlc" / "slots" / "0.lock")
        self.assertRegex(out, r"^WAIT: slot 0 is held by .*\nWAIT: place 1 in the queue, next to run\nSTART: waited \d+s\n")
        self.assertRegex(out, r"\nwaited \d+s, tested \d+s\n")
        self.assertNotIn("WAIT", (self.root / "orchestrator" / "land" / "app-1.log").read_text())
        row, = self.rows()
        self.assertEqual((row["waited"], row["testing"]), (self.verdict()["waited"], self.verdict()["testing"]))

    def test_land_says_that_another_land_of_the_repository_runs(self) -> None:
        self.pull(1, {"new.txt": "x\n"})
        out = self.waited_for(self.root / "orchestrator" / "land" / "app.lock")
        self.assertTrue(out.startswith("WAIT: another land of this repository is running"), out)

    def test_the_last_line_of_a_green_run_merges_exactly_what_was_tested(self) -> None:
        head = self.pull(1, {"new.txt": "x\n"})
        code, out = self.land()
        self.assertEqual(code, 0, out)
        self.assertEqual(out.splitlines()[-1], f"gh pr merge {url_of(1)} --merge --match-head-commit {head}")

    def test_green_on_its_own_branch_and_red_on_the_merged_tree_exits_1(self) -> None:
        self.pull(1, {"expected": "1\n", "note": "relies on value 1\n"})
        self.main({"value": "2\n"})
        code, out = self.land()
        self.assertEqual(code, 1, out)
        self.assertFalse(self.verdict()["green"])
        self.assertNotIn("gh pr merge", out)

    def test_the_definition_comes_from_the_base_never_from_the_pull_request(self) -> None:
        self.pull(1, {"value": "2\n", "sdlc.check.json": json.dumps({"check": ["test"], "commands": {"test": "true"}})})
        code, out = self.land()
        self.assertNotEqual(code, 0, out)
        self.assertEqual(self.verdict()["steps"][0]["verdict"], "fail")

    def test_the_land_list_wins_over_the_check_list(self) -> None:
        self.main({"sdlc.check.json": json.dumps({"check": ["test"], "land": ["test_all"], "commands": {"test": "false", "test_all": "true"}})})
        self.pull(1, {"new.txt": "x\n"})
        self.assertEqual(self.land()[0], 0)
        self.assertEqual([s["step"] for s in self.verdict()["steps"]], ["test_all"])

    def test_a_conflict_names_the_files_and_runs_nothing(self) -> None:
        self.pull(1, {"value": "2\n"})
        self.main({"value": "3\n"})
        code, out = self.land()
        self.assertEqual(code, 1, out)
        self.assertIn("value", out)
        self.assertEqual((self.verdict()["green"], self.verdict()["steps"]), (False, []))
        self.assertFalse((self.root / "orchestrator" / "land" / "app").exists())

    def test_a_silent_gh_writes_nothing_and_exits_2(self) -> None:
        code, out = self.land()
        self.assertEqual(code, 2, out)
        self.assertIsNone(self.verdict())
        self.assertEqual(self.rows(), [])

    def test_an_older_green_verdict_does_not_survive_an_early_end(self) -> None:
        self.pull(1, {"new.txt": "x\n"})
        self.assertEqual(self.land()[0], 0)
        self.prs[url_of(1)]["headRefOid"] = "0" * 40
        code, out = self.land()
        self.assertEqual(code, 2, out)
        self.assertFalse(self.verdict()["green"])
        self.prs.clear()
        self.assertEqual(self.land()[0], 2)
        self.assertFalse(self.verdict()["green"])

    def test_a_repository_outside_the_fleet_exits_2(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fleet_land.land(self.root, ["https://github.com/evil/app/pull/1"]), 2)
            self.assertEqual(fleet_land.land(self.root, ["not-a-url"]), 2)

    def test_a_tool_that_is_missing_writes_no_verdict_and_exits_2(self) -> None:
        self.main({"sdlc.check.json": json.dumps({"check": ["test"], "commands": {"test": "no-such-tool-xyz"}})})
        self.pull(1, {"new.txt": "x\n"})
        code, out = self.land()
        self.assertEqual(code, 2, out)
        self.assertIn(str(self.root / "orchestrator" / "land" / "app"), out)
        self.assertIsNone(self.verdict())

    def test_a_second_pull_request_reuses_the_worktree_and_sees_none_of_the_first(self) -> None:
        self.main({"sdlc.check.json": json.dumps({"check": ["test"], "commands": {
            "test": "test ! -e only-in-first && test ! -e left.tmp && touch left.tmp"}}), ".gitignore": "*.tmp\nnode_modules\n"})
        self.pull(1, {"only-in-first": "x\n"})
        self.pull(2, {"new.txt": "x\n"})
        self.assertEqual(self.land(1)[0], 1)
        worktree = self.root / "orchestrator" / "land" / "app"
        (worktree / "node_modules").mkdir()
        (worktree / "node_modules" / "installed").touch()
        (worktree / "left.tmp").touch()
        code, out = self.land(2)
        self.assertEqual(code, 0, out)
        self.assertTrue((worktree / "node_modules" / "installed").exists(), "dependencies are installed once and stay")

    def test_a_step_sees_no_sdlc_variable_and_the_caller_keeps_its_own(self) -> None:
        seen = self.tmp / "seen"
        os.environ.update(SDLC_AGENT_NAME="orchestrator", SDLC_FLEET_ROOT=str(self.root))
        for number, after in ((1, "true"), (2, "false")):
            self.main({"sdlc.check.json": json.dumps({"check": ["test"], "commands": {"test": f"env > '{seen}'; {after}"}})})
            self.pull(number, {f"new{number}": "x\n"})
            before = dict(os.environ)
            self.land(number)
            variables = dict(line.split("=", 1) for line in seen.read_text().splitlines() if line.startswith("SDLC_"))
            self.assertEqual(list(variables), ["SDLC_DATA_DIR"])
            self.assertNotEqual(variables["SDLC_DATA_DIR"], before["SDLC_DATA_DIR"])
            self.assertEqual(dict(os.environ), before)
        self.pull(3, {"new3": "x\n"})
        before = dict(os.environ)
        with unittest.mock.patch("check.run_one", side_effect=RuntimeError("boom")):
            code, out = self.land(3)
        self.assertEqual((code, self.verdict(3)), (2, None), out)
        self.assertEqual(dict(os.environ), before)


class Holds(Land):
    def held(self, files: dict, **answer) -> list[str]:
        self.pull(1, files, **answer)
        code, out = self.land()
        self.assertEqual(code, 3, out)
        self.assertIn("the owner merges this one", out)
        self.assertNotIn("gh pr merge", out)
        verdict = self.verdict()
        self.assertEqual([s["step"] for s in verdict["steps"]], ["test"], "a held pull request is tested too")
        return verdict["holds"]

    def test_a_draft_is_held(self) -> None:
        self.assertEqual(self.held({"new.txt": "x\n"}, isDraft=True), ["the PR is a draft"])

    def test_a_change_to_the_definition_is_held(self) -> None:
        changed = json.dumps({**self.definition, "ratchet": {"test": 1}})
        self.assertEqual(self.held({"sdlc.check.json": changed}), ["it changes sdlc.check.json"])

    def test_a_deleted_test_file_is_held(self) -> None:
        self.assertEqual(self.held({"tests/test_a.py": None}), ["it deletes or renames a test file: tests/test_a.py"])

    def test_a_renamed_test_file_is_held(self) -> None:
        self.assertEqual(self.held({"tests/test_a.py": None, "lib/a.py": "a = 1\n"}), ["it deletes or renames a test file: tests/test_a.py"])

    def test_an_ordinary_change_has_no_hold(self) -> None:
        self.pull(1, {"new.txt": "x\n", "tests/test_a.py": "a = 2\n", "tests/test_b.py": "b = 1\n"})
        self.assertEqual(self.land()[0], 0)
        self.assertEqual(self.verdict()["holds"], [])

    def test_what_the_base_changed_since_is_not_the_pull_requests(self) -> None:
        self.pull(1, {"new.txt": "x\n"})
        self.main({"tests/test_a.py": None})
        self.assertEqual(self.land()[0], 0, "the changes are those from the merge base to the head")


class Settle(Land):
    def merged(self, number: int = 1) -> None:
        """GitHub merges the PR into whatever main is now, and reports the merge commit."""
        git(self.work, "switch", "-q", "main")
        git(self.work, "merge", "-q", "--no-ff", f"pr{number}", "-m", f"merge {number}")
        git(self.work, "push", "-q", str(self.origin), "main:main")
        self.prs[url_of(number)].update(state="MERGED", mergeCommit={"oid": git(self.work, "rev-parse", "HEAD")})

    def tested(self) -> None:
        self.pull(1, {"new.txt": "x\n"})
        self.assertEqual(self.land()[0], 0)

    def test_the_merge_commit_holds_the_tested_tree(self) -> None:
        self.tested()
        self.merged()
        self.main({"later.txt": "another PR merged since\n"})
        code, out = self.land()
        self.assertEqual(code, 0, out)
        self.assertIs(self.verdict()["tree_matches"], True)
        self.assertTrue(self.verdict()["green"], "settling does not revoke")
        self.assertEqual([row.get("tree_matches") for row in self.rows()], [None, True])

    def test_the_base_moved_during_the_run(self) -> None:
        self.tested()
        self.main({"other.txt": "merged first\n"})
        self.merged()
        code, out = self.land()
        self.assertEqual(code, 1, out)
        self.assertIn("the base moved during the run: check the base as it is now", out)
        self.assertIs(self.verdict()["tree_matches"], False)

    def test_a_merged_pull_request_nobody_tested(self) -> None:
        self.pull(1, {"new.txt": "x\n"})
        self.merged()
        code, out = self.land()
        self.assertEqual(code, 1, out)
        self.assertIn("nobody tested it", out)
        self.assertEqual((self.verdict(), self.rows()), (None, []))

    def test_a_head_pushed_after_the_run_was_not_tested(self) -> None:
        self.tested()
        self.pull(1, {"later.txt": "pushed after the run\n"})
        self.merged()
        code, out = self.land()
        self.assertEqual(code, 1, out)
        self.assertIn("nobody tested it", out)

    def test_a_second_settle_writes_no_second_row(self) -> None:
        self.tested()
        self.merged()
        self.assertEqual(self.land()[0], 0)
        self.assertEqual(self.land()[0], 0)
        self.assertEqual(len(self.rows()), 2)

    def test_a_merge_commit_that_cannot_be_fetched_exits_2(self) -> None:
        self.tested()
        self.prs[url_of(1)].update(state="MERGED", mergeCommit={"oid": "1" * 40})
        code, out = self.land()
        self.assertEqual(code, 2, out)
        self.assertNotIn("tree_matches", self.verdict())


class FailsClosed(Land):
    def worktree(self) -> Path:
        return self.root / "orchestrator" / "land" / "app"

    def green(self, number: int = 1, **files) -> None:
        self.pull(number, {f"new{number}.txt": "x\n", **files})
        code, out = self.land(number)
        self.assertEqual(code, 0, out)

    def test_a_pull_request_into_another_branch_than_the_fleets_base_is_not_judged(self) -> None:
        self.pull(1, {"new.txt": "x\n"}, baseRefName="side")
        git(self.work, "push", "-q", str(self.origin), "pr1:side")
        code, out = self.land()
        self.assertEqual((code, self.verdict()), (2, None), out)
        self.assertIn("main", out)

    def test_a_pull_request_retargeted_during_the_run_gets_no_verdict(self) -> None:
        self.pull(1, {"new.txt": "x\n"})
        calls = []

        def moving(repo, *args: str) -> str:
            calls.append(args)
            return json.dumps({**self.prs[url_of(1)], "baseRefName": "main" if len(calls) == 1 else "side"})

        self.gh = moving
        code, out = self.land()
        self.assertEqual((code, self.verdict()), (2, None), out)

    def test_a_test_file_turned_into_a_link_is_held(self) -> None:
        git(self.work, "switch", "-q", "-C", "pr1", "main")
        (self.work / "tests" / "test_a.py").unlink()
        (self.work / "tests" / "test_a.py").symlink_to("../value")
        head = self.commit({}, "link")
        git(self.work, "push", "-q", "-f", str(self.origin), "pr1:refs/pull/1/head")
        self.prs[url_of(1)] = {"number": 1, "headRefOid": head, "baseRefName": "main", "isDraft": False, "state": "OPEN", "mergeCommit": None}
        self.assertEqual(self.land()[0], 3)

    def test_files_an_earlier_pull_request_tracked_under_a_dependency_folder_are_gone(self) -> None:
        self.green(1, **{"node_modules/planted": "x\n"})
        self.green(2)
        self.assertFalse((self.worktree() / "node_modules" / "planted").exists())

    def test_a_worktree_left_locked_or_without_its_store_recovers(self) -> None:
        self.green(1)
        gitdir = Path(git(self.worktree(), "rev-parse", "--absolute-git-dir"))
        (gitdir / "index.lock").touch()
        self.green(2)
        (self.worktree() / ".git").write_text(f"gitdir: {self.tmp / 'gone'}\n")
        self.green(3)

    def test_a_link_where_the_base_is_noted_is_replaced_not_followed(self) -> None:
        outside = self.tmp / "outside"
        outside.mkdir()
        git(self.work, "switch", "-q", "-C", "pr1", "main")
        (self.work / ".sdlc").symlink_to(outside)
        head = self.commit({}, "link")
        git(self.work, "push", "-q", "-f", str(self.origin), "pr1:refs/pull/1/head")
        self.prs[url_of(1)] = {"number": 1, "headRefOid": head, "baseRefName": "main", "isDraft": False, "state": "OPEN", "mergeCommit": None}
        self.land()
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_hook_planted_in_the_store_does_not_run(self) -> None:
        self.green(1)
        fired = self.tmp / "fired"
        hooks = Path(git(self.worktree(), "rev-parse", "--path-format=absolute", "--git-common-dir")) / "hooks"
        hooks.mkdir(exist_ok=True)
        for name in ("post-checkout", "post-index-change"):
            (hooks / name).write_text(f"#!/bin/sh\ntouch '{fired}'\n")
            (hooks / name).chmod(0o755)
        self.green(2)
        self.assertFalse(fired.exists())

    def test_a_red_perf_gate_is_red(self) -> None:
        self.main({"sdlc.check.json": json.dumps({**self.definition, "commands": {**self.definition["commands"], "perf": "false"}})})
        self.pull(1, {"page.tsx": "export const x = 1\n"})
        code, out = self.land()
        self.assertEqual((code, self.verdict()["green"]), (1, False), out)
        self.assertNotIn("gh pr merge", out)

    def test_a_fetch_that_hangs_exits_2(self) -> None:
        self.pull(1, {"new.txt": "x\n"})
        real = subprocess.run

        def slow(command, *args, **kwargs):
            if "fetch" in command and "--no-tags" in command:
                raise subprocess.TimeoutExpired(command, kwargs["timeout"])
            return real(command, *args, **kwargs)

        with unittest.mock.patch("subprocess.run", slow):
            code, out = self.land()
        self.assertEqual((code, self.verdict()), (2, None), out)

    def test_the_owners_own_ssh_command_is_not_overridden(self) -> None:
        os.environ.pop("GIT_SSH_COMMAND", None)
        os.environ.pop("GIT_SSH", None)
        git(self.work, "config", "core.sshCommand", "ssh -i /the/owners/key")
        self.assertEqual(land_tree.ssh_env(self.work), {})
        git(self.work, "config", "--unset", "core.sshCommand")
        self.assertEqual(land_tree.ssh_env(self.work), {"GIT_SSH_COMMAND": "ssh -oBatchMode=yes"})

    def test_a_file_name_that_is_not_utf8_does_not_jam_the_worktree(self) -> None:
        self.assertEqual(land_tree.git(self.work, "log", "-1", "--format=%x80").returncode, 0)

    def test_another_owners_pull_request_of_the_same_name_revokes_nothing(self) -> None:
        self.green(1)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fleet_land.land(self.root, ["https://github.com/other/app/pull/1"]), 2)
        self.assertTrue(self.verdict()["green"])

    def test_a_cleanup_that_times_out_keeps_the_runs_answer(self) -> None:
        self.pull(1, {"new.txt": "x\n"})
        real = subprocess.run

        def slow(command, *args, **kwargs):
            if "update-ref" in command and "-d" in command:
                raise subprocess.TimeoutExpired(command, kwargs["timeout"])
            return real(command, *args, **kwargs)

        with unittest.mock.patch("subprocess.run", slow):
            code, out = self.land()
        self.assertEqual((code, self.verdict()["green"]), (0, True), out)

    def test_a_step_over_its_time_limit_is_red(self) -> None:
        self.main({"sdlc.check.json": json.dumps({"check": ["test"], "land": ["test"], "timeout_s": 1, "commands": {"test": "sleep 30"}})})
        self.pull(1, {"new.txt": "x\n"})
        code, out = self.land()
        self.assertEqual((code, self.verdict()["green"], self.verdict()["steps"][0]["verdict"]), (1, False, "fail"), out)

    def test_a_run_that_takes_a_check_slot_leaves_the_environment_as_it_was(self) -> None:
        os.environ["SDLC_FLEET_ROOT"] = str(self.root)
        fleet = json.loads((self.root / ".sdlc" / "fleet.json").read_text())
        (self.root / ".sdlc" / "fleet.json").write_text(json.dumps({**fleet, "check_slots": 1}))
        self.pull(1, {"new.txt": "x\n"})
        before = dict(os.environ)
        self.assertEqual(self.land()[0], 0)
        self.assertEqual(dict(os.environ), before)

    def test_a_closed_pull_request_loses_its_green(self) -> None:
        self.green(1)
        self.prs[url_of(1)]["state"] = "CLOSED"
        self.assertEqual(self.land()[0], 2)
        self.assertFalse(self.verdict()["green"])

    def test_a_run_that_ends_before_it_starts_revokes_too(self) -> None:
        self.green(1)
        (self.root / ".sdlc" / "fleet.json").write_text(json.dumps({"name": "epic", "agents": []}))
        self.assertEqual(self.land()[0], 2)
        self.assertFalse(self.verdict()["green"])

    def test_the_url_is_read_whatever_its_case(self) -> None:
        self.pull(1, {"new.txt": "x\n"})
        with fleetpatch.patch("gh_out", self.gh), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fleet_land.land(self.root, ["https://github.com/O/App/pull/1"]), 0)
        self.assertEqual(self.verdict()["url"], url_of(1))

    def test_settling_a_red_verdict_on_the_same_tree_says_it_was_not_green(self) -> None:
        self.pull(1, {"value": "2\n"})
        self.assertEqual(self.land()[0], 1)
        git(self.work, "merge", "-q", "--no-ff", "pr1", "-m", "merge")
        git(self.work, "push", "-q", str(self.origin), "main:main")
        self.prs[url_of(1)].update(state="MERGED", mergeCommit={"oid": git(self.work, "rev-parse", "HEAD")})
        code, out = self.land()
        self.assertEqual(code, 0, out)
        self.assertIn("but the verdict was not green", out)


class NoDefinition(Land):
    definition = None

    def test_a_base_without_a_definition_exits_3_with_no_green_verdict(self) -> None:
        self.pull(1, {"sdlc.check.json": json.dumps({"check": ["test"], "commands": {"test": "true"}})})
        code, out = self.land()
        self.assertEqual(code, 3, out)
        self.assertIn("no tracked definition on main: only the owner can add one", out)
        self.assertIsNone(self.verdict())


if __name__ == "__main__":
    unittest.main()
