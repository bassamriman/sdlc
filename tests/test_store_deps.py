"""Dependencies installed once per lockfile hash, and fleet-level caches. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import shlex
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from test_store_worktree import clone_of, git, make_fleet

import fleet  # noqa: E402
import fleetpatch
import fleet_deps  # noqa: E402


def fleet_with_deps(shared: bool = True, names=("a", "b")) -> tuple[Path, Path]:
    """Agents on a repo with a lockfile whose 'install' records each run in a counter file."""
    counter = Path(tempfile.mkdtemp()) / "runs"
    script = f"mkdir -p node_modules/p && cp package-lock.json node_modules/p/i && echo run >> {shlex.quote(str(counter))}"
    deps = [{"lockfile": "package-lock.json", "dir": "node_modules", "command": f"sh -c {shlex.quote(script)}", "shared": shared}]
    with unittest.mock.patch.object(fleet_deps, "specs_for", return_value=deps):
        root = make_fleet(names=(), deps=deps)
        origin = root.parent / "app"
        (origin / "package-lock.json").write_text("v1")
        git(origin, "add", "-A")
        git(origin, "commit", "-qm", "lock")
        spec = json.loads((root / ".sdlc" / "fleet.json").read_text())
        spec["agents"] = [{"name": n, "repo": str(origin), "branch": f"feat-{n}"} for n in names]
        (root / "fleet.json").write_text(json.dumps(spec))
        fleet.init(root / "fleet.json")
    return root, counter


def runs(counter: Path) -> int:
    return len(counter.read_text().split()) if counter.exists() else 0


class Deps(unittest.TestCase):
    def test_two_agents_on_one_lockfile_install_once(self) -> None:
        root, counter = fleet_with_deps()
        self.assertEqual(runs(counter), 1)
        for name in ("a", "b"):
            self.assertEqual((clone_of(root, name) / "node_modules" / "p" / "i").read_text(), "v1")
        self.assertEqual(len(list((root / ".sdlc" / "deps").iterdir())), 1)

    def test_a_changed_lockfile_is_a_new_key_and_the_unused_one_is_dropped(self) -> None:
        root, counter = fleet_with_deps(names=("a",))
        a = clone_of(root, "a")
        (a / "package-lock.json").write_text("v2")
        with fleetpatch.patch("listing_or_none", return_value=[]):
            report = fleet_deps.sync_deps(root, run=True)
        self.assertEqual(runs(counter), 2)
        self.assertEqual((a / "node_modules" / "p" / "i").read_text(), "v2")
        self.assertEqual(len(report["dropped"]), 1)
        self.assertEqual(len(list((root / ".sdlc" / "deps").iterdir())), 1)

    def test_an_unshared_install_runs_in_every_workspace(self) -> None:
        _, counter = fleet_with_deps(shared=False)
        self.assertEqual(runs(counter), 2)

    def test_a_failed_install_is_reported_and_leaves_no_half_directory(self) -> None:
        root = make_fleet(names=("a",))
        a = clone_of(root, "a")
        (a / "lock").write_text("v")
        spec = {"lockfile": "lock", "dir": "node_modules", "command": "sh -c 'mkdir node_modules; echo boom >&2; exit 1'", "shared": True}
        outcome = fleet_deps.provide(root, a, spec)
        self.assertIn("boom", outcome)
        self.assertFalse((a / "node_modules").exists())

    def test_packs_declare_lockfiles_and_pnpm_links_from_its_own_store(self) -> None:
        pack = json.loads((Path(__file__).resolve().parent.parent / "stacks" / "typescript.json").read_text())
        by_lock = {d["lockfile"]: d for d in pack["deps"]}
        self.assertFalse(by_lock["pnpm-lock.yaml"]["shared"], "pnpm already hard-links from its store, workspaces included")
        self.assertTrue(by_lock["package-lock.json"]["shared"])


class Caches(unittest.TestCase):
    def env(self, root: Path, home: Path, extra=None) -> dict:
        spec = fleet.load_fleet(root)
        with unittest.mock.patch.dict(os.environ, {"HOME": str(home)}):
            os.environ.pop("PLAYWRIGHT_BROWSERS_PATH", None)
            return fleet.agent_env(root, spec["agents"][0], {**spec, **(extra or {})})

    def test_build_cache_is_one_folder_for_the_fleet(self) -> None:
        root = make_fleet()
        env = self.env(root, Path(tempfile.mkdtemp()))
        self.assertEqual(env["TURBO_CACHE_DIR"], str(root / ".sdlc" / "cache" / "turbo"))
        self.assertEqual(env["PLAYWRIGHT_BROWSERS_PATH"], str(root / ".sdlc" / "cache" / "ms-playwright"))

    def test_browsers_the_user_already_has_are_not_downloaded_again(self) -> None:
        root, home = make_fleet(), Path(tempfile.mkdtemp())
        (home / "Library" / "Caches" / "ms-playwright").mkdir(parents=True)
        self.assertNotIn("PLAYWRIGHT_BROWSERS_PATH", self.env(root, home))

    def test_the_fleet_definition_wins(self) -> None:
        root = make_fleet()
        env = self.env(root, Path(tempfile.mkdtemp()), {"env": {"TURBO_CACHE_DIR": "/elsewhere"}})
        self.assertEqual(env["TURBO_CACHE_DIR"], "/elsewhere")


if __name__ == "__main__":
    unittest.main()
