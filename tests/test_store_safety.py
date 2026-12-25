"""Nothing is lost and nothing outside its folder is touched. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import unittest
import unittest.mock

from test_store_worktree import Hermetic, clone_of, git, make_fleet

import fleet  # noqa: E402
import fleet_deps  # noqa: E402
import fleet_migrate  # noqa: E402
import fleet_store  # noqa: E402
import fleet_reap  # noqa: E402
import fleetpatch  # noqa: E402
import guard  # noqa: E402
from test_store_reap import no_sessions, save_done  # noqa: E402


class Safety(Hermetic):
    def test_cleanup_keeps_a_copy_of_ignored_files_and_leaves_other_files_of_the_agent(self) -> None:
        root = make_fleet()
        a = clone_of(root, "a")
        save_done(a)
        (a / ".env").write_text("SECRET=1")
        (a.parent / "notes.md").write_text("mine")
        with no_sessions():
            fleet_reap.reap(root, run=True, finished=False)
        self.assertFalse(a.exists())
        self.assertEqual((root / ".sdlc" / "archive" / "a" / "ignored" / ".env").read_text(), "SECRET=1")
        self.assertEqual((a.parent / "notes.md").read_text(), "mine")

    def test_migration_leaves_a_clone_whose_session_is_alive_or_that_has_hooks(self) -> None:
        root = make_fleet(workspace="clone")
        with fleetpatch.patch("session_state", return_value="idle"), fleetpatch.patch("listing_or_none", return_value=[]):
            self.assertEqual(len(fleet_migrate.migrate(root, run=True)["skipped"]), 2)
        hook = clone_of(root, "a") / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\n")
        git(clone_of(root, "b"), "tag", "keep-me")
        with no_sessions():
            report = fleet_migrate.migrate(root, run=True)
        self.assertEqual([s["agent"] for s in report["skipped"]], ["a"])
        self.assertIn("keep-me", git(clone_of(root, "b"), "tag", "--list"))

    def test_deleting_a_full_or_already_cleaned_clone_keeps_the_outbox(self) -> None:
        root = make_fleet(workspace="clone")
        for name in ("a", "b"):
            (root / name / "outbox.jsonl").write_text("{}\n")
        fleet_store.remove_workspace(clone_of(root, "a"))
        fleet_store.remove_workspace(clone_of(root, "a"))  # already gone: nothing else goes
        self.assertFalse(clone_of(root, "a").exists())
        self.assertTrue((root / "a" / "outbox.jsonl").is_file())

    def test_patterns_only_the_old_clone_ignored_stay_ignored_after_migration(self) -> None:
        root = make_fleet(workspace="clone")
        a = clone_of(root, "a")
        with (a / ".git" / "info" / "exclude").open("a") as f:
            f.write("secrets.txt\n")
        (a / "secrets.txt").write_text("s")
        with no_sessions():
            fleet_migrate.migrate(root, run=True)
        self.assertEqual((a / "secrets.txt").read_text(), "s")
        self.assertEqual(git(a, "status", "--porcelain"), "")

    def test_an_agent_name_that_leaves_the_fleet_folder_is_refused(self) -> None:
        root = make_fleet(names=("a",))
        path = root / ".sdlc" / "fleet.json"
        for name in (".", "..", "", "x/y"):
            spec = json.loads(path.read_text())
            spec["agents"][0]["name"] = name
            path.write_text(json.dumps(spec))
            with self.assertRaises(SystemExit, msg=name):
                fleet.load_fleet(root)

    def test_a_dependency_path_outside_the_workspace_is_ignored(self) -> None:
        root = make_fleet(names=("a",))
        a = clone_of(root, "a")
        for bad in ({"lockfile": "src.py", "dir": ".."}, {"lockfile": "src.py", "dir": "/tmp/x"}, {"lockfile": "src.py", "dir": "."}):
            self.assertEqual(fleet_deps.specs_for({"deps": [{**bad, "command": "true"}]}, a), [], bad)

    def test_deps_run_meets_a_gate(self) -> None:
        self.assertEqual(guard.fleet_gate("python3 /p/fleet.py deps --run"), "launch")


if __name__ == "__main__":
    unittest.main()
