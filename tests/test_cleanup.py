"""Retired clones lose their rebuildable leftovers. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import subprocess
import unittest
import unittest.mock

from test_fleet_slices import clone_dir, fleet, make_root


def git(repo, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args], check=True, capture_output=True)


def dirty_clone(root):
    """A real clone with a commit, a tracked build/ dir, and rebuildable leftovers (10 KB in node_modules)."""
    repo = clone_dir(root).parent
    git(repo, "init", "-q")
    (repo / "build").mkdir()
    (repo / "build" / "keep.txt").write_text("tracked")
    (repo / "src.py").write_text("x")
    git(repo, "add", "build", "src.py")
    git(repo, "commit", "-qm", "work")
    (repo / "node_modules" / "pkg").mkdir(parents=True)
    (repo / "node_modules" / "pkg" / "big.js").write_text("x" * 10_000)
    (repo / "web" / "dist").mkdir(parents=True)
    (repo / "web" / "dist" / "a.js").write_text("y")
    (repo / ".pytest_cache").mkdir()
    (repo / ".pytest_cache" / "v").write_text("z")
    return repo


class Leftovers(unittest.TestCase):
    def test_only_untracked_rebuildable_directories_are_removed_and_the_space_is_counted(self) -> None:
        repo = dirty_clone(make_root())
        plan = fleet.clean_clone(repo, fleet.CLEAN_DEFAULT, run=False)
        self.assertTrue((repo / "node_modules").exists(), "a dry run removes nothing")
        self.assertGreaterEqual(plan["freed_bytes"], 10_000)
        done = fleet.clean_clone(repo, fleet.CLEAN_DEFAULT, run=True)
        self.assertEqual(done["freed_bytes"], plan["freed_bytes"])
        for gone in ("node_modules", "web/dist", ".pytest_cache"):
            self.assertFalse((repo / gone).exists(), gone)
        self.assertTrue((repo / "build" / "keep.txt").exists(), "a tracked directory is work, not a leftover")
        self.assertTrue((repo / ".git").exists())
        self.assertEqual(subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True).stdout.strip(), "")

    def test_the_list_is_configurable_in_fleet_json(self) -> None:
        root = make_root()
        self.assertEqual(fleet.clean_names(root), fleet.CLEAN_DEFAULT)
        spec = json.loads((root / ".sdlc" / "fleet.json").read_text())
        (root / ".sdlc" / "fleet.json").write_text(json.dumps({**spec, "clean": ["out"]}))
        self.assertEqual(fleet.clean_names(root), ["out"])

    def test_retire_cleans_a_kept_clone_and_prints_the_space_freed(self) -> None:
        root = make_root()
        repo = dirty_clone(root)
        agent = fleet.load_fleet(root)["agents"][0]
        plan = fleet.retire_plan(root, agent, [])
        self.assertEqual(plan["clone"], "kept")
        self.assertGreaterEqual(plan["freed_bytes"], 10_000)
        self.assertIn("freed", plan)
        self.assertTrue((repo / "node_modules").exists())
        with unittest.mock.patch.object(fleet, "stop_and_wait"):
            fleet.retire_run(root, plan)
        self.assertFalse((repo / "node_modules").exists())

    def test_prune_cleans_the_clones_of_retired_agents_only(self) -> None:
        root = make_root()
        repo = dirty_clone(root)
        with unittest.mock.patch.object(fleet, "prune_victims", return_value=[]):
            self.assertEqual(fleet.prune(root, finished=False, run=True)["cleaned"], [])
            self.assertTrue((repo / "node_modules").exists(), "an active agent's clone is never touched")
            fleet._store(fleet.retired_file(root), ["api"])
            would = fleet.prune(root, finished=False, run=False)
            self.assertEqual(would["would_clean"][0]["agent"], "api")
            self.assertTrue((repo / "node_modules").exists())
            done = fleet.prune(root, finished=False, run=True)
        self.assertGreaterEqual(done["cleaned"][0]["freed_bytes"], 10_000)
        self.assertFalse((repo / "node_modules").exists())


if __name__ == "__main__":
    unittest.main()
