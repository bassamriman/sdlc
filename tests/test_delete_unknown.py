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
                fleetpatch.patch("session_id", return_value="0" * 36), fleetpatch.patch("stop_and_wait", return_value=stopped), \
                contextlib.redirect_stdout(out):
            code = fleet.retire(root, ["a", "--delete-clone", "--run", *flags])
        return root, code, out.getvalue()

    def test_a_failed_listing_changes_nothing_with_or_without_force(self) -> None:
        for flags in ((), ("--force",)):
            root, code, out = self.retire(*flags, listing=None)
            self.assertEqual((code, fleet.retired(root), clone_of(root, "a").exists()), (2, set(), True), flags)
            self.assertIn("could not be listed", out)

    def test_a_process_that_did_not_stop_keeps_the_folder(self) -> None:
        root, code, out = self.retire(listing=[], stopped=False)
        self.assertEqual((code, fleet.retired(root), clone_of(root, "a").exists()), (1, set(), True))
        self.assertIn("its process did not stop", out)

    def test_an_empty_listing_that_succeeded_removes_as_before(self) -> None:
        root, code, _ = self.retire(listing=[])
        self.assertEqual((code, fleet.retired(root), clone_of(root, "a").exists()), (0, {"a"}, False))


class ResetSavesFirst(Hermetic):
    def reset(self, root: Path) -> tuple[list[str], str | None]:
        """reset agent `a`, which has a session; returns the order of stop, backup and remove, and why it was refused."""
        events, real, fleet_spec = [], subprocess.run, fleet.load_fleet(root)

        def run(command, *args, **kwargs):
            if command[0] == "claude":
                events.append("remove" if command[1] == "rm" else command[1])
                return subprocess.CompletedProcess(command, 0, "", "")
            if "update-ref" in command:
                events.append("backup")
            return real(command, *args, **kwargs)

        with fleetpatch.patch("listing_or_none", return_value=[]), fleetpatch.patch("listed_sessions", return_value=[]), \
                fleetpatch.patch("session_id", return_value="0" * 36), \
                fleetpatch.patch("stop_and_wait", side_effect=lambda *a: events.append("stop") or True), \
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
        self.assertIn("nothing was reset", str(why))

    def test_a_workspace_whose_store_is_gone_is_left_alone(self) -> None:
        root, a = self.working()
        lose_store(root)
        events, why = self.reset(root)
        self.assertEqual(events, ["stop"])
        self.assertIn("git could not answer", str(why))
        self.assertTrue((a / ".sdlc" / "context.md").is_file() and (a / "new.py").is_file())

    def test_an_agent_with_nothing_to_keep_resets_as_before(self) -> None:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"))
        self.assertEqual(self.reset(root), (["stop", "remove"], None))
        self.assertEqual(git(clone_of(root, "a"), "branch", "--list", "backup/*"), "")


if __name__ == "__main__":
    unittest.main()
