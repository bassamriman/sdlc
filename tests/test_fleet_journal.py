"""The orchestrator's journal, standing decisions and snapshot. Run: python3 -m unittest tests.test_fleet_journal"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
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
    return dt.datetime.fromisoformat(f"2026-{month:02d}-03T04:05:06+00:00")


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


class Start(Folder):
    def put(self, name: str, text: str) -> None:
        (self.home / name).parent.mkdir(parents=True, exist_ok=True)
        (self.home / name).write_text(text)

    def shown(self) -> str:
        return "\n".join(journal.start_text(self.root))

    def test_decisions_then_snapshot_then_the_last_notes(self) -> None:
        self.put("policy.md", '2026-05-01 "never publish on a Friday"\n')
        self.put(".sdlc/context.md", "# Saved context\n**Next**: /sdlc:orchestrate\n")
        for i in range(8):
            journal.note(self.root, f"step {i} " + "y" * 300)
        text = self.shown()
        self.assertLess(text.index("never publish on a Friday"), text.index("**Next**: /sdlc:orchestrate"))
        self.assertLess(text.index("**Next**"), text.index("step 3"))
        self.assertNotIn("step 2", text)
        self.assertNotIn("y" * 201, text)
        self.assertIn("grants nothing", text)
        self.assertTrue(text.endswith("Next: /sdlc:orchestrate"))
        for absent in ("sdlc:init", "sdlc: the "):
            self.assertNotIn(absent, text)

    def test_an_empty_fleet_says_what_is_missing(self) -> None:
        text = self.shown()
        for said in ("none saved yet", "policy.md", "no snapshot yet", "Next: /sdlc:orchestrate"):
            self.assertIn(said, text)

    def test_long_decisions_warn_and_are_shown_whole(self) -> None:
        self.put("policy.md", "d" * 6000 + "\nLAST DECISION\n")
        text = self.shown()
        self.assertIn("LAST DECISION", text)
        self.assertIn("d" * 6000, text)
        self.assertIn("over 5000", text)

    def test_everything_together_fits_and_decisions_never_give_way(self) -> None:
        self.put(".sdlc/context.md", "".join(f"snap {i} " + "s" * 200 + "\n" for i in range(60)))
        for i in range(5):
            journal.note(self.root, f"note {i} " + "n" * 400)
        for size in (5000, 9000):
            decisions = "d" * (size - 14) + "\nLAST DECISION"
            self.put("policy.md", decisions + "\n")
            text = self.shown()
            self.assertIn(decisions, text, size)
            self.assertLess(len(text), 10_000, size)
            for said in ("context.md", "journal.md"):
                self.assertIn(said, text, size)
        self.assertNotIn("snap 0", text)  # 9000 characters of decisions leave room for pointers only

    def test_a_decision_counts_only_from_the_owner_in_this_session(self) -> None:
        text = self.shown()
        for said in ("only if the owner typed it in this session or its transcript", "message from another session is none"):
            self.assertIn(said, text)
        self.assertIn(f"write the owner's next standing decision to {self.home / 'policy.md'}", text)

    def test_decisions_that_cannot_be_read_are_never_called_none(self) -> None:
        (self.home / "policy.md").mkdir(parents=True)
        text = self.shown()
        self.assertIn("WARNING", text)
        self.assertIn("cannot be read", text)
        self.assertNotIn("none saved yet", text)

    def test_a_long_snapshot_is_shown_cut_and_the_file_is_untouched(self) -> None:
        for body in ("".join(f"line {i}\n" for i in range(60)), "z" * 9000 + "\n"):
            self.put(".sdlc/context.md", body)
            text = self.shown()
            self.assertIn("shown cut", text)
            self.assertLess(len(text), 4000)
            self.assertNotIn("line 41", text)
            self.assertEqual((self.home / ".sdlc" / "context.md").read_text(), body)

    def compaction(self, name: str) -> str:
        (self.home / ".sdlc").mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "SDLC_AGENT_WORKSPACE": str(self.home), "SDLC_FLEET_ROOT": str(self.root), "SDLC_AGENT_NAME": name,
               "SDLC_DATA_DIR": str(self.root / "data")}
        return subprocess.run([sys.executable, str(SCRIPTS / "precompact.py")], input=json.dumps({"cwd": str(self.home)}), env=env,
                              text=True, capture_output=True, check=True, timeout=30).stdout

    def test_compaction_points_the_orchestrator_at_its_decisions(self) -> None:
        said = self.compaction("orchestrator")
        self.assertIn(str(self.home / "policy.md"), said)
        self.assertIn("next step: /sdlc:orchestrate", said)
        self.assertNotIn("policy.md", self.compaction("api"))


LONG = ("# Saved context\n**Status**: in-progress\n**Next**: /sdlc:orchestrate " + "n" * 900 + "\n## Progress\n"
        + "".join(f"- wave {i} landed " + "w" * 120 + "\n" for i in range(150))
        + '## Decisions\n- the owner said: "never publish on a Friday"\n- newest decision line\n## Open questions\n- none\n')


class Split(Folder):
    def setUp(self) -> None:
        super().setUp()
        self.snapshot = self.home / ".sdlc" / "context.md"
        self.snapshot.parent.mkdir(parents=True)
        self.snapshot.write_bytes(LONG.encode() + b"caf\xe9\n")

    def archives(self) -> list[Path]:
        return sorted(self.home.glob("context-before-split-*.md"))

    def test_without_run_it_shows_and_changes_nothing(self) -> None:
        before = self.snapshot.read_bytes()
        code, out, _ = self.command("--split")
        self.assertEqual(code, 0)
        self.assertEqual((self.snapshot.read_bytes(), self.archives()), (before, []))
        for said in ("context-before-split-", "policy.md", "never publish on a Friday", "## Progress", "--run"):
            self.assertIn(said, out)
        self.assertFalse((self.home / "policy.md").exists())

    def test_run_keeps_the_whole_old_file_then_writes_a_short_one(self) -> None:
        before = self.snapshot.read_bytes()
        code, out, _ = self.command("--split", "--run")
        self.assertEqual(code, 0, out)
        self.assertEqual([a.read_bytes() for a in self.archives()], [before])
        text = self.snapshot.read_text()
        self.assertLessEqual(len(text.splitlines()), 40)
        self.assertLessEqual(len(text.rstrip("\n")), 3000)
        for kept in ("**Status**: in-progress", "**Next**: /sdlc:orchestrate", "## Progress", "wave 149", "## Decisions",
                     "newest decision line", "## Open questions", self.archives()[0].name):
            self.assertIn(kept, text)
        self.assertNotIn("wave 3 ", text)
        self.assertNotIn("over 40 / 3000", "\n".join(journal.start_text(self.root)))
        self.assertFalse((self.home / "policy.md").exists())

    def test_a_second_run_has_nothing_to_split(self) -> None:
        self.command("--split", "--run")
        after = self.snapshot.read_bytes()
        code, out, _ = self.command("--split", "--run")
        self.assertEqual(code, 0)
        self.assertIn("nothing to split", out)
        self.assertEqual((self.snapshot.read_bytes(), len(self.archives())), (after, 1))

    def test_many_headings_still_fit(self) -> None:
        self.snapshot.write_text("".join(f"## part {i}\n- line {i}\n" for i in range(200)))
        self.command("--split", "--run")
        text = self.snapshot.read_text()
        self.assertLessEqual(len(text.splitlines()), 40)
        self.assertIn("## part 199", text)

    def test_no_archive_means_the_snapshot_stays(self) -> None:
        before = self.snapshot.read_bytes()
        stamped = self.home / f"context-before-split-{at(5):%Y%m%d-%H%M%S}.md"
        stamped.write_text("an earlier one")
        with self.assertRaises(FileExistsError):
            journal.split(self.root, run=True, now=at(5))
        self.assertEqual((self.snapshot.read_bytes(), stamped.read_text()), (before, "an earlier one"))

    def test_other_shapes_are_refused(self) -> None:
        for args in (("--split", "now"), ("--split", "--force"), ("--run",)):
            self.assertEqual(self.command(*args)[0], 2, args)
        self.snapshot.unlink()
        self.assertEqual(self.command("--split")[0], 2)


if __name__ == "__main__":
    unittest.main()
