"""The orchestrator's journal, standing decisions and snapshot. Run: python3 -m unittest tests.test_fleet_journal"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import fleet_journal as journal
import test_leftovers

test_leftovers.claim()

WRITER = """import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
import fleet_journal
fleet_journal.JOURNAL_BYTES, fleet_journal.KEEP_BYTES = 2000, 1000
for i in range(int(sys.argv[4])):
    fleet_journal.note(Path(sys.argv[2]), f"{sys.argv[3]}-{i}")
"""


def at(month: int) -> dt.datetime:
    return dt.datetime(2026, month, 3, 4, 5, 6, tzinfo=dt.timezone.utc)


class Folder(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.home = self.root / "orchestrator"

    def command(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = journal.command(self.root, list(args))
        return code, out.getvalue(), err.getvalue()

    def everything(self) -> list[str]:
        files = sorted(self.home.glob("journal-*.md")) + [self.home / "journal.md"]
        return [line for f in files for line in f.read_text().splitlines()]


class Journal(Folder):
    def limits(self, most: int, keep: int) -> None:
        before = journal.JOURNAL_BYTES, journal.KEEP_BYTES
        journal.JOURNAL_BYTES, journal.KEEP_BYTES = most, keep
        self.addCleanup(lambda: setattr(journal, "JOURNAL_BYTES", before[0]) or setattr(journal, "KEEP_BYTES", before[1]))

    def test_a_note_is_one_line_with_its_time(self) -> None:
        journal.note(self.root, "merged\n## Decisions\r\tPR\x1b[2J\x00 9\u2028end", now=at(5))
        self.assertEqual((self.home / "journal.md").read_text(), "2026-05-03T04:05:06Z merged ## Decisions  PR [2J  9 end\n")

    def test_tail_shows_the_end(self) -> None:
        for i in range(5):
            self.assertEqual(self.command(f"step {i}")[0], 0)
        code, out, _ = self.command("--tail", "2")
        self.assertEqual(code, 0)
        self.assertEqual([line.split(" ", 1)[1] for line in out.splitlines()], ["step 3", "step 4"])

    def test_a_long_or_empty_note_is_refused_and_nothing_is_written(self) -> None:
        for args in (("x" * 1001,), ("  \n ",), (), ("--tail",), ("--tail", "-1"), ("--tial", "3"), ("a", "--run")):
            code, _, err = self.command(*args)
            self.assertEqual(code, 2, args)
            self.assertTrue(err, args)
        self.assertFalse((self.home / "journal.md").exists())

    def test_words_given_apart_are_one_note(self) -> None:
        self.command("two", "words")
        self.assertTrue((self.home / "journal.md").read_text().endswith(" two words\n"))

    def test_past_the_limit_older_lines_move_whole_to_their_month(self) -> None:
        self.limits(400, 200)
        said = [f"note {i:02d} {'x' * 30}" for i in range(20)]
        for i, text in enumerate(said):
            journal.note(self.root, text, now=at(4 if i < 10 else 5))
        self.assertLessEqual((self.home / "journal.md").stat().st_size, 400)
        self.assertEqual([line.split(" ", 1)[1] for line in self.everything()], said)
        for month in ("2026-04", "2026-05"):
            moved = (self.home / f"journal-{month}.md").read_text().splitlines()
            self.assertTrue(moved and all(line.startswith(month) for line in moved), month)

    def test_a_line_typed_by_hand_is_kept_as_it_is(self) -> None:
        self.limits(100, 60)
        self.home.mkdir()
        (self.home / "journal.md").write_bytes(b"caf\xe9 without a time or a newline")
        for i in range(4):
            journal.note(self.root, f"after {i}", now=at(6))
        held = b"".join(f.read_bytes() for f in self.home.glob("journal*.md"))
        self.assertIn(b"caf\xe9 without a time or a newline\n", held)
        self.assertEqual(held.count(b"\n"), 5)

    def test_two_writers_at_once_lose_no_line(self) -> None:
        writers = [subprocess.Popen([sys.executable, "-c", WRITER, str(SCRIPTS), str(self.root), who, "100"]) for who in ("a", "b")]
        self.assertEqual([w.wait(timeout=60) for w in writers], [0, 0])
        self.assertEqual(sorted(line.split(" ", 1)[1] for line in self.everything()), sorted(f"{w}-{i}" for w in "ab" for i in range(100)))


if __name__ == "__main__":
    unittest.main()
