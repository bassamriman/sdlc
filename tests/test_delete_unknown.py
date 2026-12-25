"""A deletion that does not know keeps, and says why. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import io
import os
import shutil
import unittest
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


if __name__ == "__main__":
    unittest.main()
