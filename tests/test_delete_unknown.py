"""A deletion that does not know keeps, and says why. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
