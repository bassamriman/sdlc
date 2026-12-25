"""One git store per fleet, one worktree per agent. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import fixtures
import fleetpatch  # noqa: F401  (puts scripts/ on sys.path)

import fleet  # noqa: E402
import fleet_store
import state  # noqa: E402


REPORTS: dict = {}


def git(repo, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def build_fleet(base: Path, names: tuple, extra: dict) -> dict:
    """A real origin repo with one commit on main, and an initialised fleet of agents on it."""
    origin = base / "app"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    (origin / "src.py").write_text("x = 1\n")
    (origin / ".gitignore").write_text("node_modules\n.env\n")
    git(origin, "add", "-A")
    git(origin, "commit", "-qm", "one")
    root = base / "fleet"
    root.mkdir()
    spec = {"name": "epic", "base": "main", "limits": {"free_gb": 0},
            "agents": [{"name": n, "repo": str(origin), "branch": f"feat-{n}"} for n in names], **extra}
    (root / "fleet.json").write_text(json.dumps(spec))
    return fleet.init(root / "fleet.json")


def store_name(base: Path) -> str:
    """The folder of the store every agent of the fleet under `base` shares: a hash of the source's path."""
    return fleet_store.store_dir(base / "fleet", {"repo": str(base / "app")}).name


def make_fleet(names=("a", "b"), **extra) -> Path:
    """A private fleet on its own origin. The plain shapes are built once and copied; a call that names anything init
    may act on beyond them (deps, limits) builds its own, so what a test patches around the call still applies."""
    base = Path(tempfile.mkdtemp()).resolve()
    root = base / "fleet"
    if set(extra) - {"workspace", "gates"}:
        REPORTS[root] = build_fleet(base, names, extra)
        return root
    key = f"fleet {names} {json.dumps(extra, sort_keys=True)}"
    source, report = fixtures.copy_of(key, lambda folder: build_fleet(folder, names, extra), base)
    text = json.dumps(report, default=str).replace(str(source), str(base))
    old, new, repos = store_name(source), store_name(base), root / ".sdlc" / "repos"
    if (repos / old).exists():
        (repos / old).rename(repos / new)
        fixtures.repoint(base, old, new)
        text = text.replace(old, new)
    REPORTS[root] = json.loads(text)
    return root


def clone_of(root: Path, name: str) -> Path:
    return root / name / "app"


class Hermetic(unittest.TestCase):
    """Telemetry rows go to a throwaway folder, never the user's."""

    def setUp(self) -> None:
        patched = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()})
        patched.start()
        self.addCleanup(patched.stop)


class Store(Hermetic):
    def test_agents_are_worktrees_of_one_store_on_their_own_branches(self) -> None:
        root = make_fleet()
        a, b = clone_of(root, "a"), clone_of(root, "b")
        self.assertTrue((a / ".git").is_file(), "a linked worktree has a .git file, not a copy of the objects")
        common = {git(r, "rev-parse", "--path-format=absolute", "--git-common-dir") for r in (a, b)}
        self.assertEqual(len(common), 1)
        self.assertIn(str(root / ".sdlc" / "repos"), common.pop())
        self.assertEqual([git(r, "branch", "--show-current") for r in (a, b)], ["feat-a", "feat-b"])

    def test_the_store_has_no_branch_checked_out_and_no_local_settings(self) -> None:
        """A branch checked out in the store is unusable by agents; its settings.local.json would override every agent's."""
        root = make_fleet()
        store = next((root / ".sdlc" / "repos").iterdir())
        self.assertEqual(git(store, "rev-parse", "--abbrev-ref", "HEAD"), "HEAD")
        self.assertFalse((store / ".claude" / "settings.local.json").exists())

    def test_git_excludes_reach_a_worktree(self) -> None:
        root = make_fleet()
        a = clone_of(root, "a")
        state.exclude_from_git(a)
        (a / ".sdlc").mkdir(exist_ok=True)
        (a / ".sdlc" / "x").write_text("y")
        self.assertEqual(git(a, "status", "--porcelain"), "")

    def test_trust_lists_the_store_not_each_worktree(self) -> None:
        root = make_fleet()
        report = REPORTS[root]
        self.assertTrue(any("/.sdlc/repos/" in line for line in report["trust_once"]))
        self.assertFalse(any(str(clone_of(root, "a")) in line for line in report["trust_once"]))

    def test_an_owner_can_ask_for_full_clones_that_share_objects(self) -> None:
        root = make_fleet(workspace="clone")
        a = clone_of(root, "a")
        self.assertTrue((a / ".git").is_dir())
        self.assertIn(str(root / ".sdlc" / "repos"), (a / ".git" / "objects" / "info" / "alternates").read_text())

    def test_a_worktree_that_cannot_be_added_falls_back_to_a_reference_clone(self) -> None:
        root = make_fleet(names=("a",))
        spec = json.loads((root / ".sdlc" / "fleet.json").read_text())
        store = next((root / ".sdlc" / "repos").iterdir())
        git(store, "worktree", "add", "-q", "-b", "feat-c", str(root / "elsewhere"), "origin/main")  # c's branch is taken
        spec["agents"].append({"name": "c", "repo": spec["agents"][0]["repo"], "branch": "feat-c"})
        (root / "fleet.json").write_text(json.dumps(spec))
        report = fleet.init(root / "fleet.json")
        self.assertTrue((clone_of(root, "c") / ".git").is_dir(), report)

    def test_unpushed_counts_only_this_worktrees_work(self) -> None:
        root = make_fleet()
        a, b = clone_of(root, "a"), clone_of(root, "b")
        (b / "other.py").write_text("y")
        git(b, "add", "-A")
        git(b, "commit", "-qm", "b's unpushed work")
        self.assertEqual(fleet.unpushed(a, "main"), [])
        self.assertTrue(fleet.unpushed(b, "main"))

    def test_retire_delete_clone_removes_the_worktree_and_keeps_the_branch(self) -> None:
        root = make_fleet()
        a = clone_of(root, "a")
        store = next((root / ".sdlc" / "repos").iterdir())
        with fleetpatch.patch("session_id", return_value=None):
            plan = fleet.retire_plan(root, fleet.load_fleet(root)["agents"][0], ["--delete-clone"])
            fleet.retire_run(root, plan)
        self.assertFalse(a.exists())
        self.assertIn("feat-a", git(store, "branch", "--list", "feat-a"))
        self.assertNotIn(str(a), git(store, "worktree", "list"))


if __name__ == "__main__":
    unittest.main()
