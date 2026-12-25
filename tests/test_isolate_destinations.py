"""isolate.py judges what a command writes, not every path on its line. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from test_false_stops import Hook


@unittest.skipIf(os.path.realpath(tempfile.gettempdir()).startswith(("/tmp", "/private/tmp")), "every session may write below /tmp")
class TwoClones(Hook):
    """The session's clone and the folders it may only read, all real so that every path counts as a place."""

    def setUp(self) -> None:
        super().setUp()
        self.shared, self.other = self.home / "resources", self.home / "peer"
        for folder in (self.shared, self.other / "docs", self.work / "repo" / "docs"):
            folder.mkdir(parents=True)

    def assert_passes(self, *commands: str) -> None:
        for command in commands:
            line = command.replace("<resources>", str(self.shared)).replace("<other>", str(self.other))
            with self.subTest(command=command):
                self.assertIsNone(self.bash(line), line)

    def assert_asks(self, *commands: str) -> None:
        for command in commands:
            line = command.replace("<resources>", str(self.shared)).replace("<other>", str(self.other))
            with self.subTest(command=command):
                self.assertEqual(self.bash(line), "ask", line)


class Destinations(TwoClones):
    def test_a_source_is_read_not_written(self) -> None:
        self.assert_passes("cp <resources>/spec.md docs/", "cp -r <other>/docs docs/", "cp -a <resources>/a <resources>/b docs/",
                           "rsync -a --delete <other>/docs/ docs/", "install -p <resources>/spec.md docs/spec.md")

    def test_a_pattern_or_mode_is_not_a_path(self) -> None:
        self.assert_passes("sed -i '' -e 's#/a#/b#' notes.md", "sed -i 's#/usr/x#/etc/y#' notes.md", "sed -i -e s#/etc/a#b# notes.md",
                           "perl -pi -e 's#/etc/a#b#' notes.md", "chmod u+x docs/run.sh")

    def test_prose_around_a_write_is_not_a_destination(self) -> None:
        self.assert_passes("cp notes.md docs/ # see <other>/docs", "cp notes.md docs/x.md </etc/hosts", "cp notes.md docs/x.md 2>&1",
                           "rm docs/x # not <other>/docs",
                           "cd docs && cp <resources>/spec.md . && ls")

    def test_a_write_verb_on_a_line_with_a_web_address(self) -> None:
        self.assert_passes("cp notes.md docs/ # https://example.com/a/b", "rm docs/x </dev/null # from https://example.com/a")

    def test_what_is_written_is_still_judged(self) -> None:
        self.assert_asks("cp <resources>/spec.md <other>/docs/", "sed -i '' -e s/a/b/ <other>/docs/x", "perl -pi -e s/a/b/ <other>/docs/x",
                         "chmod 700 <other>/docs", "rm <other>/docs/x # tidy", "cp notes.md docs/ <other>/docs/",
                         "cp a docs/\\\n <other>/docs/", "cp a <other>/docs/ &>log", "(cp a <other>/docs/)", "cp a <other>/docs/ <<<x")

    def test_an_unfamiliar_shape_keeps_the_whole_line(self) -> None:
        self.assert_asks("cp --no-clobber=x <resources>/a docs/", "ln -s <other>/docs alias", "rsync -a --partial-dir <other>/docs a docs/",
                         "sed -i -f <other>/script notes.md", "perl -pi -e 'system(q(rm -rf <other>/docs))' notes.md")


if __name__ == "__main__":
    unittest.main()
