"""A deletion that does not know keeps, and says why. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import io
import os
import shutil
import subprocess
import unittest
import unittest.mock
from pathlib import Path

from test_store_reap import (
    fleet,
    fleet_migrate,
    fleet_reap,
    fleetpatch,
    no_sessions,
    save_done,
)
from test_store_worktree import Hermetic, clone_of, git, make_fleet

import fleet_store


def lose_store(root: Path) -> None:
    """Every worktree's .git file now points at a store that no longer exists."""
    shutil.move(str(root / ".sdlc" / "repos"), str(root.parent / "gone"))


def retire_delete(root: Path) -> dict:
    with no_sessions(), fleetpatch.patch("session_id", return_value=None):
        plan = fleet.retire_plan(root, fleet.load_fleet(root)["agents"][0], ["--delete-clone"])
        fleet.retire_run(root, plan)
    return plan


class GitDoesNotAnswer(Hermetic):
    def test_a_worktree_without_its_store_is_unpushed_work(self) -> None:
        root = make_fleet(names=("a",))
        lose_store(root)
        lost = fleet.unpushed(clone_of(root, "a"), "main")
        self.assertIn(f"git could not answer in {clone_of(root, 'a')}: ", lost[0])

    def test_a_healthy_pushed_clone_still_has_nothing_to_lose(self) -> None:
        root = make_fleet(names=("a",), workspace="clone")
        self.assertEqual(fleet.unpushed(clone_of(root, "a"), "main"), [])

    def test_the_reaper_retire_and_sweep_keep_the_folder(self) -> None:
        root = make_fleet(names=("a",))
        a = clone_of(root, "a")
        save_done(a)
        lose_store(root)
        with no_sessions():
            report = fleet_reap.reap(root, run=True, finished=False)
            stale = fleet_reap.sweep(root.parent, days=-1)
        self.assertEqual(([r["agent"] for r in report["kept"]], report["removed"], stale), (["a"], [], []))
        self.assertIn("git could not answer", report["kept"][0]["why"])
        self.assertEqual(retire_delete(root)["clone"], "kept")
        self.assertTrue(a.exists())

    def test_migrate_keeps_a_clone_git_cannot_read(self) -> None:
        root = make_fleet(names=("a",), workspace="clone")
        a = clone_of(root, "a")
        (a / ".git" / "index").write_text("garbage")
        with no_sessions():
            report = fleet_migrate.migrate(root, run=True)
        self.assertIn("git could not answer", report["skipped"][0]["why"])
        self.assertTrue((a / ".git").is_dir())


class StashIsWork(Hermetic):
    def test_a_full_clone_with_a_stash_is_kept_and_names_it(self) -> None:
        root = make_fleet(names=("a",), workspace="clone")
        a = clone_of(root, "a")
        (a / "src.py").write_text("changed")
        git(a, "stash")
        plan = retire_delete(root)
        self.assertEqual(plan["clone"], "kept")
        self.assertIn("stash@{0}", plan["unpushed"][0])
        self.assertTrue(a.exists())

    def test_a_stash_in_one_worktree_blocks_no_other(self) -> None:
        root = make_fleet()
        a, b = clone_of(root, "a"), clone_of(root, "b")
        (a / "src.py").write_text("changed")
        git(a, "stash")
        self.assertEqual((fleet.unpushed(a, "main"), fleet.unpushed(b, "main")), ([], []))


def lock(root: Path, name: str) -> None:
    """git refuses to remove a locked worktree, even with one --force."""
    git(next((root / ".sdlc" / "repos").iterdir()), "worktree", "lock", str(clone_of(root, name)))


class NeverFallsBackToDeleting(Hermetic):
    def reaped_with(self, root: Path) -> dict:
        Path(os.environ["SDLC_DATA_DIR"], "telemetry.on").write_text("")
        with no_sessions():
            report = fleet_reap.reap(root, run=True, finished=False)
        self.assertTrue(clone_of(root, "a").exists())
        self.assertEqual(([r["agent"] for r in report["kept"]], report["removed"], report["freed_bytes"]), (["a"], [], 0))
        self.assertNotIn("a", fleet._load(fleet_reap.reaped_file(root), {}))
        rows = Path(os.environ["SDLC_DATA_DIR"], "usage.jsonl")
        self.assertNotIn("freed", rows.read_text() if rows.is_file() else "")
        return report

    def test_a_refused_removal_is_reported_kept_and_nothing_records_it_as_cleaned(self) -> None:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"))
        lock(root, "a")
        self.assertIn("git refused", self.reaped_with(root)["kept"][0]["why"])

    def test_a_store_that_cannot_be_found_keeps_the_folder(self) -> None:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"))
        lose_store(root)
        with fleetpatch.patch("unpushed", return_value=[]):  # the store went after the work was checked
            self.assertIn("its store cannot be found", self.reaped_with(root)["kept"][0]["why"])

    def test_a_kept_folder_is_kept_again_on_the_next_pass_with_an_ignored_symlink(self) -> None:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"))
        (clone_of(root, "a") / ".env").symlink_to("src.py")
        lock(root, "a")
        for _ in range(2):
            self.assertIn("git refused", self.reaped_with(root)["kept"][0]["why"])

    def test_a_link_inside_an_ignored_folder_does_not_stop_a_later_removal(self) -> None:
        root = make_fleet(names=("a",))
        a = clone_of(root, "a")
        save_done(a)
        (a / ".env").mkdir()
        (a / ".env" / "link").symlink_to("../src.py")
        lock(root, "a")
        for _ in range(2):
            self.assertIn("git refused", self.reaped_with(root)["kept"][0]["why"])
        git(next((root / ".sdlc" / "repos").iterdir()), "worktree", "unlock", str(a))
        with no_sessions():
            fleet_reap.reap(root, run=True, finished=False)
        self.assertFalse(a.exists())

    def test_retire_keeps_the_folder_says_why_and_does_not_mark_the_agent_retired(self) -> None:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"))
        lock(root, "a")
        out = io.StringIO()
        with no_sessions(), fleetpatch.patch("session_id", return_value=None), contextlib.redirect_stdout(out):
            code = fleet.retire(root, ["a", "--delete-clone", "--run"])
        self.assertEqual((code, fleet.retired(root)), (1, set()))
        self.assertIn("git refused", out.getvalue())
        self.assertTrue(clone_of(root, "a").exists())


@contextlib.contextmanager
def unlisted():
    """`claude agents` gives no answer, and the real `claude` is never run."""
    with fleetpatch.patch("listing_or_none", return_value=None), fleetpatch.patch("listed_sessions", return_value=[]):
        yield


class GitAnswersForAnotherFolder(Hermetic):
    def test_a_folder_that_lost_its_git_inside_another_repository_is_kept(self) -> None:
        root = make_fleet(names=("a",), workspace="clone")
        a = clone_of(root, "a")
        git(root, "init", "-q")
        (root / ".git" / "info" / "exclude").write_text("*\n")  # the enclosing repository has nothing to say about the folder
        shutil.rmtree(a / ".git")
        self.assertIn("git could not answer", " ".join(fleet.unpushed(a, "main")))
        self.assertEqual(retire_delete(root)["clone"], "kept")
        self.assertTrue(a.exists())

    def test_a_workspace_reached_through_a_link_is_still_itself(self) -> None:
        root = make_fleet(names=("a",))
        link = root.parent / "linked"
        link.symlink_to(clone_of(root, "a"))
        self.assertEqual(fleet.unpushed(link, "main"), [])


class OneGitCommandDoesNotAnswer(Hermetic):
    def test_each_command_unpushed_asks_is_unknown_when_it_alone_fails(self) -> None:
        root = make_fleet(names=("a",), workspace="clone")
        real = fleet_store.git_try
        for command in ("status", "for-each-ref", "stash", "log"):
            def fails(repo: Path, *args: str, command: str = command) -> tuple[bool, str, str]:
                return (False, "", "boom") if args[0] == command else real(repo, *args)

            with self.subTest(command), fleetpatch.patch("git_try", side_effect=fails):
                self.assertIn("boom", fleet.unpushed(clone_of(root, "a"), "main")[0])

    def test_a_cherry_that_fails_does_not_read_as_landed(self) -> None:
        root = make_fleet(names=("a",), workspace="clone")
        a, real = clone_of(root, "a"), fleet_store.git_try
        (a / "w.py").write_text("w")
        git(a, "add", "-A")
        git(a, "commit", "-qm", "unpushed")

        def fails(repo: Path, *args: str) -> tuple[bool, str, str]:
            return (False, "", "boom") if args[0] == "cherry" else real(repo, *args)

        with fleetpatch.patch("git_try", side_effect=fails):
            self.assertFalse(fleet.landed_on(a, "feat-a", "origin/main"))
            self.assertIn("unpushed", " ".join(fleet.unpushed(a, "main")))

    def test_a_git_that_hangs_or_is_missing_keeps_the_folder(self) -> None:
        root = make_fleet(names=("a",))
        a = clone_of(root, "a")
        for error in (subprocess.TimeoutExpired("git", 60), OSError("no git")):
            with unittest.mock.patch.object(fleet_store.subprocess, "run", side_effect=error):
                self.assertIn("git could not answer", fleet.unpushed(a, "main")[0])


class ArchivingAgain(Hermetic):
    def test_an_earlier_archived_link_is_replaced_and_never_followed(self) -> None:
        root = make_fleet(names=("a",))
        a, archive, outside = clone_of(root, "a"), root.parent / "archive", root.parent / "outside"
        (a / ".env").mkdir()
        (a / ".env" / "link").symlink_to("x")
        outside.mkdir()
        (outside / "link").symlink_to("x")
        archive.mkdir()
        (archive / ".env").symlink_to(outside)  # an earlier pass saw a link where there is now a folder
        fleet_migrate.carry(a, archive, skip=set())
        self.assertTrue((outside / "link").is_symlink())
        self.assertFalse((archive / ".env").is_symlink())


class ArchivingOverNestedLinks(Hermetic):
    def test_a_link_that_became_a_file_folder_or_parent_is_never_written_through(self) -> None:
        root = make_fleet(names=("a",))
        a, archive, outside = clone_of(root, "a"), root.parent / "archive", root.parent / "outside"
        (a / ".env" / "folder").mkdir(parents=True)
        (a / ".env" / "folder" / "new").write_text("n")
        (a / ".env" / "file").write_text("now a file")
        outside.mkdir()
        (outside / "file").write_text("untouched")
        (archive / ".env").mkdir(parents=True)
        (archive / ".env" / "file").symlink_to(outside / "file")
        (archive / ".env" / "folder").symlink_to(outside)
        fleet_migrate.carry(a, archive, skip=set())
        self.assertEqual(((outside / "file").read_text(), (outside / "new").exists()), ("untouched", False))
        self.assertEqual((archive / ".env" / "folder" / "new").read_text(), "n")

        shutil.rmtree(archive / ".env")
        (archive / ".env").symlink_to(outside)
        fleet_migrate.clear_links(a, archive, Path(".env/file"))  # a linked parent is cleared too
        self.assertFalse((archive / ".env").is_symlink())


class ListingDoesNotAnswer(Hermetic):
    def test_the_reaper_removes_nothing_not_even_shared_installs(self) -> None:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"))
        (root / ".sdlc" / "deps" / "k").mkdir(parents=True)
        with unlisted():
            report = fleet_reap.reap(root, run=True, finished=True)
        self.assertEqual((report["removed"], report["kept"]), ([], [{"agent": "a", "why": "sessions could not be listed"}]))
        self.assertEqual(report["unlisted"], "sessions could not be listed")
        self.assertTrue(clone_of(root, "a").exists() and (root / ".sdlc" / "deps" / "k").exists())

    def test_migrate_converts_nothing(self) -> None:
        root = make_fleet(names=("a",), workspace="clone")
        with unlisted():
            report = fleet_migrate.migrate(root, run=True)
        self.assertEqual(report["skipped"], [{"agent": "a", "why": "sessions could not be listed"}])
        self.assertTrue((clone_of(root, "a") / ".git").is_dir())

    def test_prune_keeps_copies_when_the_real_session_was_looked_up_in_a_failed_listing(self) -> None:
        root = make_fleet(names=("a",))
        copy = {"sessionId": "copy-2", "id": "copy", "name": "sdlc/epic/a", "status": "idle", "pid": os.getpid()}
        dead = {"sessionId": "old-1", "id": "old", "name": "sdlc/epic/a", "status": "idle"}
        for rows in ([copy], [dead, copy]):  # the cached id is not listed, or is no longer running
            with fleetpatch.patch("listed_sessions", return_value=rows), fleetpatch.patch("session_id", return_value="old-1"):
                self.assertEqual(fleet.prune_victims(root, finished=False), [], rows)


class RetireDeleteClone(Hermetic):
    def retire(self, *flags: str, listing: list | None, stopped: bool = True) -> tuple[Path, int, str]:
        root, out = make_fleet(names=("a",)), io.StringIO()
        save_done(clone_of(root, "a"))
        with fleetpatch.patch("listing_or_none", return_value=listing), fleetpatch.patch("listed_sessions", return_value=listing or []), \
                fleetpatch.patch("session_id", return_value="0" * 36), \
                fleetpatch.patch("stop_and_wait", return_value=stopped) as self.stop, contextlib.redirect_stdout(out):
            code = fleet.retire(root, ["a", "--delete-clone", "--run", *flags])
        return root, code, out.getvalue()

    def test_a_failed_listing_changes_nothing_with_or_without_force(self) -> None:
        for flags in ((), ("--force",)):
            root, code, out = self.retire(*flags, listing=None)
            self.assertEqual((code, fleet.retired(root), clone_of(root, "a").exists()), (2, set(), True), flags)
            self.assertIn("could not be listed", out)
            self.stop.assert_not_called()

    def test_a_plain_retire_still_retires_when_the_process_does_not_stop(self) -> None:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"))
        with fleetpatch.patch("listed_sessions", return_value=[]), fleetpatch.patch("session_id", return_value="0" * 36), \
                fleetpatch.patch("stop_and_wait", return_value=False), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fleet.retire(root, ["a", "--run"]), 0)
        self.assertEqual(fleet.retired(root), {"a"})

    def test_a_process_that_did_not_stop_keeps_the_folder(self) -> None:
        root, code, out = self.retire(listing=[], stopped=False)
        self.assertEqual((code, fleet.retired(root), clone_of(root, "a").exists()), (1, set(), True))
        self.assertIn("its process did not stop", out)

    def test_an_empty_listing_that_succeeded_removes_as_before(self) -> None:
        root, code, _ = self.retire(listing=[])
        self.assertEqual((code, fleet.retired(root), clone_of(root, "a").exists()), (0, {"a"}, False))


class ResetSavesFirst(Hermetic):
    def setUp(self) -> None:
        super().setUp()
        who = {f"GIT_{role}_{part}": "t@t" for role in ("AUTHOR", "COMMITTER") for part in ("NAME", "EMAIL")}
        patched = unittest.mock.patch.dict(os.environ, who)  # the backup is a real commit, whatever this machine configures
        patched.start()
        self.addCleanup(patched.stop)

    def reset(self, root: Path, *, stopped: bool = True, broken: str = "") -> tuple[list[str], str | None]:
        """reset agent `a`, which has a session; returns the order of stop, backup and remove, and why it was refused."""
        events, real, fleet_spec = [], subprocess.run, fleet.load_fleet(root)

        def run(command, *args, **kwargs):
            if command[0] == "claude":
                events.append("remove" if command[1] == "rm" else command[1])
                return subprocess.CompletedProcess(command, 0, "", "")
            if broken and command[3:] == broken.split():
                return subprocess.CompletedProcess(command, 128, "", "fatal: broken")
            if "update-ref" in command:
                events.append("backup")
            return real(command, *args, **kwargs)

        with fleetpatch.patch("listing_or_none", return_value=[]), fleetpatch.patch("listed_sessions", return_value=[]), \
                fleetpatch.patch("session_id", return_value="0" * 36), \
                fleetpatch.patch("stop_and_wait", side_effect=lambda *a: events.append("stop") or stopped), \
                unittest.mock.patch.object(subprocess, "run", side_effect=run):
            try:
                fleet.reset_run(root, fleet_spec["agents"][0], fleet_spec)
            except SystemExit as e:
                return events, str(e)
        return events, None

    def working(self) -> tuple[Path, Path]:
        root = make_fleet(names=("a",))
        a = clone_of(root, "a")
        save_done(a, "in-progress")
        (a / "src.py").write_text("x = 2\n")
        (a / "new.py").write_text("y\n")
        return root, a

    def test_a_commit_that_fails_leaves_the_files_the_state_and_the_session(self) -> None:
        root, a = self.working()
        folders = [next((root / ".sdlc" / "repos").iterdir()) / ".git" / "objects"]
        folders += [p for p in folders[0].rglob("*") if p.is_dir()]
        for folder in folders:
            folder.chmod(0o555)
            self.addCleanup(folder.chmod, 0o755)
        before = git(a, "status", "--porcelain"), git(a, "branch", "--show-current")
        events, why = self.reset(root)
        self.assertEqual(events, ["stop"])
        self.assertIn("nothing was reset", str(why))
        self.assertRegex(str(why), "(?i)permission|unable|insufficient")  # git's own error, not a later refusal
        self.assertEqual((git(a, "status", "--porcelain"), git(a, "branch", "--show-current")), before)
        self.assertTrue((a / ".sdlc" / "context.md").is_file())

    def test_the_work_is_saved_before_the_session_and_state_go(self) -> None:
        root, a = self.working()
        events, why = self.reset(root)
        self.assertEqual((events, why), (["stop", "backup", "remove"], None))
        backup = git(a, "branch", "--list", "backup/a-*", "--format=%(refname:short)")
        self.assertEqual((git(a, "show", f"{backup}:src.py"), git(a, "show", f"{backup}:new.py")), ("x = 2", "y"))
        self.assertEqual((git(a, "status", "--porcelain"), git(a, "branch", "--show-current")), ("", "feat-a"))
        self.assertFalse((a / ".sdlc" / "context.md").exists() or (a / "new.py").exists())

    def test_commits_the_backup_would_not_hold_refuse_the_reset(self) -> None:
        root, a = self.working()
        git(a, "add", "new.py")
        git(a, "commit", "-qm", "only on feat-a")
        git(a, "switch", "-q", "-c", "elsewhere", "HEAD~1")
        tip = git(a, "rev-parse", "feat-a")
        events, why = self.reset(root)
        self.assertEqual((events, git(a, "rev-parse", "feat-a")), (["stop"], tip))
        self.assertIn("feat-a has commits the backup would not hold", str(why))

    def test_a_workspace_whose_store_is_gone_is_left_alone(self) -> None:
        root, a = self.working()
        lose_store(root)
        events, why = self.reset(root)
        self.assertEqual(events, ["stop"])
        self.assertIn("git could not answer", str(why))
        self.assertTrue((a / ".sdlc" / "context.md").is_file() and (a / "new.py").is_file())

    def test_a_session_that_does_not_stop_resets_nothing(self) -> None:
        root, a = self.working()
        events, why = self.reset(root, stopped=False)
        self.assertEqual(events, ["stop"])
        self.assertIn("did not stop", str(why))
        self.assertTrue((a / ".sdlc" / "context.md").is_file() and (a / "new.py").is_file())

    def test_a_locked_index_leaves_head_on_the_agent_branch(self) -> None:
        root, a = self.working()
        lock_file = Path(git(a, "rev-parse", "--path-format=absolute", "--git-path", "index.lock"))
        lock_file.write_text("")
        events, why = self.reset(root)
        self.assertEqual((events, git(a, "branch", "--show-current")), (["stop"], "feat-a"))
        self.assertIn("nothing was reset", str(why))
        self.assertTrue((a / "new.py").is_file() and (a / ".sdlc" / "context.md").is_file())

    def test_a_locked_index_refuses_even_with_nothing_to_back_up(self) -> None:
        root = make_fleet(names=("a",))
        a = clone_of(root, "a")
        save_done(a)
        Path(git(a, "rev-parse", "--path-format=absolute", "--git-path", "index.lock")).write_text("")
        events, why = self.reset(root)
        self.assertEqual(events, ["stop"])
        self.assertIn("index.lock", str(why))
        self.assertTrue((a / ".sdlc" / "context.md").is_file())

    def test_a_failure_after_head_moved_puts_head_back(self) -> None:
        root, a = self.working()
        events, why = self.reset(root, broken="reset -q")
        self.assertEqual((events, git(a, "branch", "--show-current")), (["stop", "backup"], "feat-a"))
        self.assertIn("nothing was reset", str(why))

    def test_commits_on_the_agent_branch_refuse_even_with_nothing_to_back_up(self) -> None:
        root = make_fleet(names=("a",))
        a = clone_of(root, "a")
        save_done(a)
        git(a, "commit", "-q", "--allow-empty", "-m", "only on feat-a")
        git(a, "switch", "-q", "--detach", "HEAD~1")
        tip = git(a, "rev-parse", "feat-a")
        events, why = self.reset(root)
        self.assertEqual((events, git(a, "rev-parse", "feat-a")), (["stop"], tip))
        self.assertIn("feat-a has commits", str(why))
        self.assertIn("push or merge it", str(why))
        self.assertNotIn("delete", str(why))

    def test_the_backup_of_a_merge_in_progress_keeps_both_parents(self) -> None:
        root, a = self.working()
        git(a, "stash", "-u")
        git(a, "switch", "-q", "-c", "side")
        (a / "side.py").write_text("s")
        git(a, "add", "side.py")
        git(a, "commit", "-qm", "side work")
        git(a, "switch", "-q", "feat-a")
        git(a, "merge", "-q", "--no-ff", "--no-commit", "side")
        merged = git(a, "rev-parse", "side")
        self.assertEqual(self.reset(root)[1], None)
        backup = git(a, "branch", "--list", "backup/a-*", "--format=%(refname:short)")
        self.assertEqual(git(a, "rev-parse", f"{backup}^2"), merged)

    def test_an_agent_with_nothing_to_keep_resets_as_before(self) -> None:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"))
        self.assertEqual(self.reset(root), (["stop", "remove"], None))
        self.assertEqual(git(clone_of(root, "a"), "branch", "--list", "backup/*"), "")


if __name__ == "__main__":
    unittest.main()
