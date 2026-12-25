"""A copy of a built fixture is the test's own: nothing in it still points at the template or at another copy."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

# isort: off
import test_0hermetic  # noqa: F401  (a lone run of this module gets the scratch HOME)
import fixtures
from test_store_worktree import REPORTS, clone_of, make_fleet  # first: it puts scripts/ on the path

import fleet_store
# isort: on


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def build(base: Path) -> None:
    """A bare remote, a clone that pushes to it, and a linked worktree of the clone."""
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(base / "origin.git")], check=True)
    subprocess.run(["git", "clone", "-q", str(base / "origin.git"), str(base / "work")], check=True, capture_output=True)
    git(base / "work", "commit", "-qm", "one", "--allow-empty")
    git(base / "work", "push", "-q", "origin", "HEAD:main")
    git(base / "work", "worktree", "add", "-q", "-b", "side", str(base / "side"))


class Copies(unittest.TestCase):
    def copy(self) -> tuple[Path, Path]:
        into = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, into, True)
        source, _ = fixtures.copy_of("fixtures.copies", build, into)
        return source, into

    def test_a_copy_shares_nothing(self) -> None:
        source, first = self.copy()
        _, second = self.copy()
        for folder in (first, second):
            self.assertEqual(git(folder / "work", "remote", "get-url", "origin"), str(folder / "origin.git"))
            self.assertEqual(git(folder / "side", "rev-parse", "--path-format=absolute", "--git-common-dir"), str(folder / "work" / ".git"))
        untouched = [git(f / "origin.git", "rev-parse", "main") for f in (source, second)]
        git(first / "side", "commit", "-qm", "mine", "--allow-empty")
        git(first / "side", "push", "-q", "origin", "HEAD:main")
        self.assertEqual([git(f / "origin.git", "rev-parse", "main") for f in (source, second)], untouched)
        for folder in (source, second):
            self.assertEqual(git(folder / "side", "log", "-1", "--format=%s"), "one")

    def test_no_file_or_link_of_a_copy_names_the_template(self) -> None:
        source, into = self.copy()
        named = os.fsencode(str(source))
        for parent, folders, files in os.walk(into):
            for name in folders + files:
                path = os.path.join(parent, name)
                if os.path.islink(path):
                    self.assertNotIn(str(source), os.readlink(path))
                elif name in files:
                    with open(path, "rb") as handle:
                        self.assertNotIn(named, handle.read(), path)

    def test_a_copied_fleet_is_its_own(self) -> None:
        first, second = make_fleet(), make_fleet()
        for root in (first, second):
            common = git(clone_of(root, "a"), "rev-parse", "--path-format=absolute", "--git-common-dir")
            self.assertEqual(Path(common), fleet_store.store_dir(root, {"repo": str(root.parent / "app")}) / ".git")
            self.assertEqual(git(clone_of(root, "a"), "remote", "get-url", "origin"), str(root.parent / "app"))
            self.assertIn(str(root), str(REPORTS[root]))
        git(clone_of(first, "a"), "commit", "-qm", "mine", "--allow-empty")
        git(clone_of(first, "a"), "push", "-q", "origin", "feat-a")
        self.assertEqual(git(second.parent / "app", "branch", "--list", "feat-a"), "")
        self.assertEqual(git(clone_of(second, "a"), "log", "-1", "--format=%s"), "one")


if __name__ == "__main__":
    unittest.main()
