"""isolate.py judges what a command writes on a line of one of its exact shapes, and every path on any other line.
Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from test_false_stops import Hook, isolate


@unittest.skipIf(os.path.realpath(tempfile.gettempdir()).startswith(("/tmp", "/private/tmp")), "every session may write below /tmp")
class TwoClones(Hook):
    """The session's clone and the folders it may only read, all real so that every path counts as a place."""

    def setUp(self) -> None:
        super().setUp()
        self.shared, self.other = self.home / "resources", self.home / "peer"
        for folder in (self.shared, self.other / "docs", self.work / "repo" / "docs"):
            folder.mkdir(parents=True)

    def assert_answer(self, expected: str | None, commands: tuple) -> None:
        for command in commands:
            line = command.replace("<resources>", str(self.shared)).replace("<other>", str(self.other))
            with self.subTest(command=command):
                self.assertEqual(self.bash(line), expected, line)

    def assert_passes(self, *commands: str) -> None:
        self.assert_answer(None, commands)

    def assert_asks(self, *commands: str) -> None:
        self.assert_answer("ask", commands)


class Destinations(TwoClones):
    def test_a_source_is_read_not_written(self) -> None:
        self.assert_passes("cp <resources>/spec.md docs/", "cp -r <other>/docs docs/new", "cp -a <resources>/a <resources>/b docs/",
                           "rsync -a --delete <other>/docs/ docs/new", "install -p <resources>/spec.md docs/spec.md",
                           "cp <resources>/spec.md docs/ 2>&1 | tail -3", "cd docs && cp <resources>/spec.md . && ls")

    def test_a_sed_pattern_is_not_a_path(self) -> None:
        self.assert_passes("sed -i '' -e 's#/a#/b#' notes.md", "sed -i '' 's#/usr/x#/etc/y#' notes.md",
                           "sed -i.bak -e 's|/etc/a|b|g' notes.md", "cd docs && sed -i '' 's#/etc/a#b#;3d' notes.md")

    def test_what_is_written_is_still_judged(self) -> None:
        self.assert_asks("cp <resources>/spec.md <other>/docs/", "sed -i '' -e s/a/b/ <other>/docs/x", "cp notes.md docs/ <other>/docs/")

    def test_any_other_shape_is_judged_in_full(self) -> None:
        self.assert_asks(
            "cp notes.md docs/ # see <other>/docs", "cp notes.md docs/x.md </etc/hosts", "rm docs/x # not <other>/docs",
            "sed -i 's#/usr/x#/etc/y#' notes.md", "perl -pi -e 's#/etc/a#b#' notes.md", "cp <resources>/spec.md docs/; ls",
            "cp <resources>/spec.md docs/ && cp <resources>/spec.md docs/", "cp <resources>/spec.md docs/\u202fx",
            "cp <resources>/spec.md docs/ > out", "ln -s <other>/docs alias", "cp -t docs <other>/x", "cp <resources>/spec.md .claude/")

    def test_a_library_script_stays_code_however_it_is_spelled(self) -> None:
        library = self.home / "lib" / "python3"
        library.mkdir(parents=True)
        body = f"<<'EOF'\nopen('{self.other}/x','w')\nEOF"
        (self.home / "manage.py").symlink_to(self.home / "plain.py")  # the name counts, not only where it leads
        self.assert_asks(f"python3 {self.home}/manage.py {body}")
        self.assert_asks(f"cd {library} && python3 code.py {body}", f"python3 {self.home}/lib/./python3/code.py {body}",
                         f"python3 {self.home}/LIB/Python3/code.py {body}")

    def test_one_copy_cannot_make_a_link_and_write_through_it(self) -> None:
        for name in ("a", "b"):
            (self.other / name).mkdir()
        (self.other / "a" / "l").symlink_to(self.other / "victim")
        (self.other / "b" / "l").write_text("x")
        self.assert_asks("cp -P <other>/a/l <other>/b/l docs/", "cp -R <other>/a/ <other>/b/ docs/", "rsync -a <other>/a/l <other>/b/l docs/",
                         "cp -P <other>/*/l docs/")

    def test_each_file_copied_into_a_folder_is_judged(self) -> None:
        self.assertEqual(isolate.narrowed("cp notes.md docs/", str(self.work / "repo")),
                         [os.path.realpath(self.work / "repo" / name) for name in ("docs", "docs/notes.md")])


if __name__ == "__main__":
    unittest.main()
