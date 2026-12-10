"""Retired clones lose their rebuildable leftovers. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import subprocess
import unittest
import unittest.mock

from test_fleet_slices import clone_dir, fleet, make_root

import check  # noqa: E402  (scripts/ is on sys.path once test_fleet_slices is imported)


def git(repo, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args], check=True, capture_output=True)


def dirty_clone(root):
    """A real clone with a commit, a tracked build/ dir, and rebuildable leftovers (10 KB in node_modules)."""
    repo = clone_dir(root).parent
    git(repo, "init", "-q")
    (repo / "build").mkdir()
    (repo / "build" / "keep.txt").write_text("tracked")
    (repo / "src.py").write_text("x")
    (repo / ".gitignore").write_text("node_modules\ndist\n")
    git(repo, "add", "build", "src.py", ".gitignore")
    git(repo, "commit", "-qm", "work")
    (repo / "node_modules" / "pkg").mkdir(parents=True)
    (repo / "node_modules" / "pkg" / "big.js").write_text("x" * 10_000)
    (repo / "web" / "dist").mkdir(parents=True)
    (repo / "web" / "dist" / "a.js").write_text("y")
    (repo / ".pytest_cache").mkdir()
    (repo / ".pytest_cache" / "v").write_text("z")
    (repo / ".pytest_cache" / ".gitignore").write_text("*\n")  # pytest writes this itself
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

    def test_work_that_git_does_not_ignore_nested_repos_and_unreadable_trees_are_kept(self) -> None:
        repo = dirty_clone(make_root())
        (repo / "coverage").mkdir()
        (repo / "coverage" / "report.md").write_text("my notes, never committed")
        (repo / "sub" / "dist").mkdir(parents=True)
        (repo / "sub" / ".git").write_text("gitdir: elsewhere")
        (repo / "sub" / "dist" / "x").write_text("tracked inside the nested repo")
        fleet.clean_clone(repo, fleet.CLEAN_DEFAULT, run=True)
        self.assertTrue((repo / "coverage" / "report.md").exists())
        self.assertTrue((repo / "sub" / "dist" / "x").exists())
        self.assertFalse((repo / "node_modules").exists())
        with unittest.mock.patch.object(fleet.subprocess, "run", return_value=subprocess.CompletedProcess([], 128, "", "boom")):
            self.assertEqual(fleet.leftovers(repo, fleet.CLEAN_DEFAULT), [], "git failing means nothing is deleted")

    def test_self_retire_leaves_the_running_clone_alone(self) -> None:
        root = make_root()
        repo = dirty_clone(root)
        plan = fleet.retire_plan(root, fleet.load_fleet(root)["agents"][0], [])
        with unittest.mock.patch.dict(fleet.os.environ, {"SDLC_AGENT_NAME": "api"}):
            fleet.retire_run(root, plan)
        self.assertTrue((repo / "node_modules").exists())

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


def origin_with_main(root):
    """A clone whose origin/main exists, and a feature branch with one commit not on any remote."""
    repo = clone_dir(root).parent
    git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("1\n")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-qm", "base")
    git(repo, "update-ref", "refs/remotes/origin/main", "main")
    git(repo, "checkout", "-q", "-b", "f")
    (repo / "b.txt").write_text("work\n")
    git(repo, "add", "b.txt")
    git(repo, "commit", "-qm", "feature")
    return repo


class AlreadyOnBase(unittest.TestCase):
    def plan(self, root):
        return fleet.retire_plan(root, fleet.load_fleet(root)["agents"][0], ["--delete-clone"])

    def test_unmerged_work_is_still_refused(self) -> None:
        root = make_root()
        origin_with_main(root)
        plan = self.plan(root)
        self.assertEqual(len(plan["unpushed"]), 1)
        self.assertEqual(plan["clone"], "kept")

    def test_a_squash_merge_counts_as_landed(self) -> None:
        root = make_root()
        repo = origin_with_main(root)
        git(repo, "checkout", "-q", "main")
        git(repo, "merge", "--squash", "f")
        git(repo, "commit", "-qm", "squashed (#1)")
        git(repo, "update-ref", "refs/remotes/origin/main", "main")
        git(repo, "checkout", "-q", "f")
        plan = self.plan(root)
        self.assertEqual(plan["unpushed"], [])
        self.assertNotEqual(plan["clone"], "kept")

    def test_a_rebase_merge_counts_as_landed(self) -> None:
        root = make_root()
        repo = origin_with_main(root)
        git(repo, "checkout", "-q", "main")
        (repo / "c.txt").write_text("other\n")
        git(repo, "add", "c.txt")
        git(repo, "commit", "-qm", "someone else")
        git(repo, "cherry-pick", "f")
        git(repo, "update-ref", "refs/remotes/origin/main", "main")
        git(repo, "checkout", "-q", "f")
        self.assertEqual(self.plan(root)["unpushed"], [])

    def test_work_changed_on_base_afterwards_fails_closed_and_so_do_uncommitted_files(self) -> None:
        root = make_root()
        repo = origin_with_main(root)
        (repo / "d.txt").write_text("more\n")  # two commits, so the squash is not patch-equal to either
        git(repo, "add", "d.txt")
        git(repo, "commit", "-qm", "feature 2")
        git(repo, "checkout", "-q", "main")
        git(repo, "merge", "--squash", "f")
        git(repo, "commit", "-qm", "squashed")
        (repo / "b.txt").write_text("changed later\n")
        git(repo, "commit", "-qam", "later")
        git(repo, "update-ref", "refs/remotes/origin/main", "main")
        git(repo, "checkout", "-q", "f")
        self.assertEqual(len(self.plan(root)["unpushed"]), 2, "cannot prove it landed")
        (repo / "wip.txt").write_text("x")
        self.assertIn("?? wip.txt", self.plan(root)["unpushed"])

    def test_non_ascii_and_renamed_paths_are_not_mistaken_for_landed(self) -> None:
        root = make_root()
        repo = origin_with_main(root)
        git(repo, "mv", "a.txt", "é.txt")
        git(repo, "commit", "-qm", "rename")
        (repo / "b.txt").unlink()
        (repo / "é.txt").write_text("changed\n")
        git(repo, "commit", "-qam", "accent")
        self.assertEqual(len(self.plan(root)["unpushed"]), 3, "the base still has a.txt and no é.txt")


class DefaultSlots(unittest.TestCase):
    def limit(self, agents: int, cores, **extra):
        root = make_root()
        spec = json.loads((root / ".sdlc" / "fleet.json").read_text())
        spec["agents"] = [{"name": f"a{i}", "repo": "r", "branch": "b"} for i in range(agents)]
        (root / ".sdlc" / "fleet.json").write_text(json.dumps({**spec, **extra}))
        with unittest.mock.patch.object(check.os, "cpu_count", return_value=cores):
            return check.slot_limit(root)

    def test_a_fleet_of_more_than_three_agents_gets_cores_divided_by_four(self) -> None:
        self.assertEqual(self.limit(4, 10), 2)
        self.assertEqual(self.limit(9, 16), 4)

    def test_at_least_one_slot_and_none_for_small_fleets(self) -> None:
        self.assertEqual(self.limit(5, 2), 1)
        self.assertEqual(self.limit(5, None), 1, "unknown core count tightens to one")
        self.assertIsNone(self.limit(3, 16), "three agents or fewer stay unlimited")

    def test_an_explicit_key_always_wins(self) -> None:
        self.assertEqual(self.limit(9, 40, check_slots=3), 3)
        self.assertEqual(self.limit(9, 40, check_slots="x"), 1)


if __name__ == "__main__":
    unittest.main()
