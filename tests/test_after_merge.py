"""Was a merge followed by a fix: the design record's Repairs line, the lines a merge changed, and the figure mission shows."""
from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import followups
import test_loop_merges as loop

NOW = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
SLUG = "o/r"


def ago(days: float) -> dt.datetime:
    return NOW - dt.timedelta(days=days)


def url(number: int) -> str:
    return f"https://github.com/{SLUG}/pull/{number}"


class Repo:
    """A repository whose merges are dated in the past, and what gh would say of each."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.merges = folder, {}
        self.git("init", "-q", "-b", "main")
        self.commit({"README.md": "x\n"}, ago(40), "one")

    def git(self, *args: str, when: dt.datetime | None = None) -> str:
        dated = {"GIT_AUTHOR_DATE": when.isoformat(), "GIT_COMMITTER_DATE": when.isoformat()} if when else {}
        return subprocess.run(["git", "-C", str(self.folder), *args], env={**os.environ, **loop.ENV, **dated},
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files: dict, when: dt.datetime, subject: str) -> str:
        for path, text in files.items():
            target = self.folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text) if text is not None else target.unlink()
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", subject, when=when)
        return self.git("rev-parse", "HEAD")

    def pr(self, number: int, files: dict, days: float, *, squash: bool = False, opened: float | None = None) -> followups.Merge:
        when = ago(days)
        if squash:
            sha = self.commit(files, when, f"work (#{number})")
        else:
            self.git("checkout", "-q", "-b", f"b{number}")
            self.commit(files, when - dt.timedelta(minutes=5), f"work {number}")
            self.git("checkout", "-q", "main")
            self.git("merge", "-q", "--no-ff", "-m", f"Merge pull request #{number} from o/b{number}", f"b{number}", when=when)
            sha = self.git("rev-parse", "HEAD")
        made = followups.Merge(number, sha, url(number), when, ago(days + 0.01 if opened is None else opened))
        self.merges[number] = made
        return made

    def read(self, number: int) -> dict:
        return followups.reading(self.folder, self.merges[number], self.merges)


class Built(unittest.TestCase):
    def repo(self) -> Repo:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return Repo(Path(folder.name))


def record(line: str) -> dict:
    return {"docs/design/api.md": f"# api\n\n{line}\n"}


def numbers(entries: list | None) -> list | None:
    return None if entries is None else [int(r["url"].rsplit("/", 1)[1]) for r in entries]


class DeclaredTests(Built):
    def declared(self, line: str, **kwargs) -> tuple:
        repo = self.repo()
        repo.pr(1, {"a.py": "a = 1\n"}, 9)
        repo.pr(2, {"b.py": "b = 1\n"}, 8)
        repo.pr(3, record(line), 2, **kwargs)
        found = repo.read(3)
        return numbers(found["repairs"]), found["unreadable"]

    def test_numbers_hashes_and_links_read_the_same(self) -> None:
        self.assertEqual(self.declared(f"Repairs: #2, {url(1)}"), ([1, 2], []))
        self.assertEqual(self.declared("Repairs: 1 2"), ([1, 2], []))

    def test_none_is_not_the_same_as_no_line(self) -> None:
        self.assertEqual(self.declared("Repairs: none"), ([], []))
        self.assertEqual(self.declared("nothing said"), (None, []))

    def test_a_squash_merge_is_read(self) -> None:
        self.assertEqual(self.declared("Repairs: 2", squash=True), ([2], []))

    def test_what_is_not_an_earlier_merge_of_this_repository_is_unreadable(self) -> None:
        self.assertEqual(self.declared("Repairs: 1, 99, 3, https://github.com/x/y/pull/1, soon"),
                         ([1], ["99", "3", "https://github.com/x/y/pull/1", "soon"]))

    def test_a_merge_that_landed_after_this_one_was_opened_is_unreadable(self) -> None:
        self.assertEqual(self.declared("Repairs: 2", opened=8.5), ([], ["2"]))

    def test_hours_are_from_the_repaired_merge_to_the_repair(self) -> None:
        repo = self.repo()
        repo.pr(1, {"a.py": "a = 1\n"}, 3)
        repo.pr(2, record("Repairs: 1"), 1)
        self.assertEqual(repo.read(2)["repairs"], [{"url": url(1), "hours": 48.0}])

    def test_only_a_record_this_merge_changed_is_read_as_it_was_merged(self) -> None:
        repo = self.repo()
        repo.pr(1, record("Repairs: none"), 9)
        repo.pr(2, {"a.py": "a = 1\n"}, 8)
        repo.pr(3, {"docs/design/other-name.md": "Repairs: 1\n"}, 7)
        repo.commit({"docs/design/other-name.md": "Repairs: 2\n"}, ago(1), "edited later")
        self.assertIsNone(repo.read(2)["repairs"])
        self.assertEqual(numbers(repo.read(3)["repairs"]), [1])


class SweepRowTests(loop.Fleet):
    def test_each_merge_gets_one_followup_row_once(self) -> None:
        self.sweep([])
        self.move()
        self.sweep([loop.pr(1)])
        self.move()
        self.sweep([loop.pr(1)])
        self.assertEqual([(r["url"], r["epic"], r["repairs"]) for r in self.rows("followup")], [(url(1), "epic1", None)])


if __name__ == "__main__":
    unittest.main()
