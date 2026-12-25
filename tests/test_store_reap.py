"""Finished work frees its space; stale clones are only listed; full clones migrate to worktrees. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import io
import json
import os
import time
import unittest
import unittest.mock
from contextlib import redirect_stdout
from pathlib import Path

from test_store_worktree import Hermetic, clone_of, git, make_fleet

import fleet  # noqa: E402
import fleet_migrate  # noqa: E402
import fleet_reap  # noqa: E402
import guard  # noqa: E402
import fleetpatch  # noqa: E402

PR = "https://github.com/o/app/pull/1"


def save_done(repo: Path, status: str = "done") -> None:
    (repo / ".sdlc").mkdir(exist_ok=True)
    (repo / ".sdlc" / "context.md").write_text(f"**Status**: {status}\n")


@contextlib.contextmanager
def no_sessions():
    """No session of any agent, and the machine's real `claude` is never asked."""
    with fleetpatch.patch("session_state", return_value="absent"), fleetpatch.patch("listed_sessions", return_value=[]), \
            fleetpatch.patch("listing_or_none", return_value=[]):
        yield


class Reap(Hermetic):
    def test_a_done_agents_worktree_goes_its_branch_stays_and_it_still_reads_done(self) -> None:
        root = make_fleet()
        save_done(clone_of(root, "a"))
        with no_sessions():
            report = fleet_reap.reap(root, run=True, finished=False)
        self.assertEqual([r["agent"] for r in report["removed"]], ["a"])
        self.assertFalse(clone_of(root, "a").exists())
        self.assertTrue(clone_of(root, "b").exists())
        store = next((root / ".sdlc" / "repos").iterdir())
        self.assertIn("feat-a", git(store, "branch", "--list", "feat-a"))
        self.assertEqual(fleet.waves(root)["done"], ["a"])
        self.assertTrue((root / ".sdlc" / "archive" / "a" / "context.md").is_file())
        self.assertGreater(report["freed_bytes"], 0)

    def test_uncommitted_or_unpushed_work_is_kept_and_reported(self) -> None:
        root = make_fleet()
        a, b = clone_of(root, "a"), clone_of(root, "b")
        for repo in (a, b):
            save_done(repo)
        (a / "new.py").write_text("x")
        (b / "c.py").write_text("x")
        git(b, "add", "-A")
        git(b, "commit", "-qm", "not pushed")
        with no_sessions():
            report = fleet_reap.reap(root, run=True, finished=True)
        self.assertEqual({k["agent"] for k in report["kept"]}, {"a", "b"})
        self.assertTrue(a.exists() and b.exists())

    def test_busy_running_or_unmerged_agents_are_left_alone(self) -> None:
        root = make_fleet()
        save_done(clone_of(root, "a"))
        save_done(clone_of(root, "b"), "pr-open")
        with fleetpatch.patch("session_state", return_value="busy"), fleetpatch.patch("listing_or_none", return_value=[]):
            self.assertEqual(fleet_reap.reap(root, run=True, finished=False)["removed"], [])
        (clone_of(root, "a") / ".sdlc" / "state.json").write_text(json.dumps({"pr_url": PR}))
        with no_sessions(), unittest.mock.patch.object(fleet_reap, "pr_merged", return_value=None), \
                unittest.mock.patch.object(fleet_reap, "read_status", return_value={"status": "done", "pr": PR}):
            self.assertEqual(fleet_reap.reap(root, run=True, finished=False)["removed"], [], "GitHub could not confirm the merge")

    def test_the_cleanup_gate_on_ask_only_lists(self) -> None:
        root = make_fleet(gates={"cleanup": "ask"})
        save_done(clone_of(root, "a"))
        with no_sessions():
            report = fleet_reap.reap(root, run=True, finished=False)
        self.assertEqual([r["agent"] for r in report["would_remove"]], ["a"])
        self.assertTrue(clone_of(root, "a").exists())

    def test_the_epic_end_drops_shared_installs_and_caches_and_keeps_the_store(self) -> None:
        root = make_fleet()
        for name in ("a", "b"):
            save_done(clone_of(root, name))
        for part in ("deps/k", "cache/turbo"):
            (root / ".sdlc" / part).mkdir(parents=True)
            (root / ".sdlc" / part / "f").write_text("x" * 10_000)
        with no_sessions():
            report = fleet_reap.reap(root, run=True, finished=True)
        self.assertFalse((root / ".sdlc" / "deps").exists() or (root / ".sdlc" / "cache").exists())
        self.assertTrue((root / ".sdlc" / "repos").is_dir() and (root / "resources").is_dir())
        self.assertGreaterEqual(report["freed_bytes"], 20_000)

    def test_init_again_does_not_recreate_a_cleaned_workspace(self) -> None:
        root = make_fleet()
        save_done(clone_of(root, "a"))
        with no_sessions():
            fleet_reap.reap(root, run=True, finished=False)
        self.assertEqual(fleet.init(root / ".sdlc" / "fleet.json", root)["agents"]["a"], "cleaned")


class Sweep(Hermetic):
    def test_lists_old_clones_without_work_and_deletes_nothing(self) -> None:
        root = make_fleet()
        old = time.time() - 30 * 86400
        (clone_of(root, "b") / "dirty").write_text("x")
        for name in ("a", "b"):
            repo = clone_of(root, name)
            for path in fleet_reap.activity_files(repo):
                os.utime(path, (old, old))
        found = fleet_reap.sweep(root.parent, days=14)
        self.assertEqual([f["agent"] for f in found], ["a"])
        self.assertTrue(clone_of(root, "a").exists())
        self.assertEqual(fleet_reap.sweep(root.parent, days=60), [])


class Migrate(Hermetic):
    def full_clones(self) -> Path:
        root = make_fleet(workspace="clone")
        path = root / ".sdlc" / "fleet.json"
        path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text()).items() if k != "workspace"}))
        return root

    def test_dry_run_reports_space_and_changes_nothing(self) -> None:
        root = self.full_clones()
        with no_sessions():
            report = fleet_migrate.migrate(root, run=False)
        self.assertEqual([r["agent"] for r in report["would_migrate"]], ["a", "b"])
        self.assertGreater(report["would_free_bytes"], 0)
        self.assertTrue((clone_of(root, "a") / ".git").is_dir())

    def test_run_converts_and_carries_branch_state_and_ignored_files(self) -> None:
        root = self.full_clones()
        a = clone_of(root, "a")
        save_done(a, "in-progress")
        (a / ".env").write_text("SECRET=1")
        git(a, "branch", "side")
        head = git(a, "rev-parse", "HEAD")
        with no_sessions():
            report = fleet_migrate.migrate(root, run=True)
        self.assertEqual([r["agent"] for r in report["migrated"]], ["a", "b"])
        self.assertTrue((a / ".git").is_file())
        self.assertEqual((git(a, "rev-parse", "HEAD"), git(a, "branch", "--show-current")), (head, "feat-a"))
        self.assertEqual((a / ".env").read_text(), "SECRET=1")
        self.assertIn("in-progress", (a / ".sdlc" / "context.md").read_text())
        self.assertTrue(git(a, "branch", "--list", "side"))
        self.assertFalse(list(a.parent.glob("*.premigration")))
        self.assertTrue(report["trust_once"])

    def test_a_conversion_that_fails_puts_the_clone_back(self) -> None:
        root = self.full_clones()
        with no_sessions(), unittest.mock.patch.object(fleet_migrate, "add_worktree", return_value=False):
            report = fleet_migrate.migrate(root, run=True)
        self.assertEqual(len(report["skipped"]), 2)
        self.assertTrue((clone_of(root, "a") / ".git").is_dir())
        self.assertFalse(list(clone_of(root, "a").parent.glob("*.premigration")))

    def test_clones_made_at_different_times_all_convert(self) -> None:
        root = self.full_clones()
        origin = root.parent / "app"
        (origin / "later.py").write_text("y")
        git(origin, "add", "-A")
        git(origin, "commit", "-qm", "two")
        b = clone_of(root, "b")
        git(b, "fetch", "-q", "origin")
        git(b, "branch", "-f", "main", "origin/main")
        git(clone_of(root, "a"), "branch", "-f", "main", "origin/main")  # a is one commit behind b
        with no_sessions():
            report = fleet_migrate.migrate(root, run=True)
        self.assertEqual(report["skipped"], [])

    def test_clones_with_unpushed_work_or_a_stash_are_left_as_they_are(self) -> None:
        root = self.full_clones()
        a, b = clone_of(root, "a"), clone_of(root, "b")
        (a / "new.py").write_text("x")
        (b / "src.py").write_text("changed")
        git(b, "stash")
        with no_sessions():
            report = fleet_migrate.migrate(root, run=True)
        self.assertEqual({s["agent"] for s in report["skipped"]}, {"a", "b"})
        self.assertTrue((a / ".git").is_dir() and (b / ".git").is_dir())


class Guard(unittest.TestCase):
    def test_migrate_and_cleanup_commands_meet_their_gates(self) -> None:
        self.assertEqual(guard.fleet_gate("python3 /p/fleet.py migrate --run"), "clone_delete")
        self.assertEqual(guard.fleet_gate("python3 /p/fleet.py cleanup --run"), "cleanup")
        self.assertIsNone(guard.fleet_gate("python3 /p/fleet.py migrate"))
        self.assertIsNone(guard.fleet_gate("python3 /p/fleet.py sweep"))


class Cli(Hermetic):
    def test_du_cleanup_sweep_migrate_and_deps_are_fleet_commands(self) -> None:
        root = make_fleet()
        for args in (["du"], ["cleanup"], ["sweep"], ["migrate"], ["deps"]):
            out = io.StringIO()
            with redirect_stdout(out), no_sessions():
                self.assertEqual(fleet.dispatch(root, args[0], args[1:]), 0, args)
            json.loads(out.getvalue())


if __name__ == "__main__":
    unittest.main()
