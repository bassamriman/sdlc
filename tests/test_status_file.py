"""The owner's status page, orchestrator/status.md: built from disk, readable later, never a half page. Python 3.9+."""
from __future__ import annotations

import json
import sys
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "scripts")]  # so the module also runs on its own

import bus
import fleet_status
import fleetpatch
import test_0hermetic  # noqa: F401  (HOME and the claude CLI are stubbed)
from test_fleet_slices import make_root


def build(root: Path, listing=()) -> str:
    """One write with the session listing answered by the test; returns the page."""
    with fleetpatch.patch("listing_or_none", return_value=None if listing is None else list(listing)):
        assert fleet_status.write(root) is True
    return (root / bus.ORCHESTRATOR / "status.md").read_text()


def data(root: Path) -> dict:
    return json.loads((root / bus.ORCHESTRATOR / "status.json").read_text())


def section(page: str, title: str) -> str:
    return page.split(f"## {title}\n", 1)[1].split("\n## ", 1)[0].strip()


class Freshness(unittest.TestCase):
    def test_two_calls_on_an_unchanged_fleet_move_checked_at_and_not_changed_at(self) -> None:
        root = make_root()
        page = build(root)
        first = data(root)
        build(root)
        second = data(root)
        self.assertNotEqual(first["checked_at"], second["checked_at"])
        self.assertEqual(first["changed_at"], second["changed_at"])
        top = page.splitlines()
        self.assertRegex(top[0], r"^Checked at \d{4}-\d\d-\d\d \d\d:\d\d:\d\d \S+")
        self.assertEqual(top[1], "If this time is more than 5 minutes old, the watcher is not running: fleet.py up --run")

    def test_both_files_hold_the_same_content_and_no_temporary_file_stays(self) -> None:
        root = make_root()
        page = build(root)
        for lines in data(root)["sections"].values():
            for line in lines:
                self.assertIn(line, page)
        self.assertEqual(list((root / bus.ORCHESTRATOR).glob("*.tmp")), [])

    def test_a_section_that_raises_says_so_and_the_others_are_still_there(self) -> None:
        root = make_root()
        with unittest.mock.patch.object(fleet_status, "merged_lines", side_effect=KeyError("secret text")):
            page = build(root)
        self.assertEqual(section(page, "Merged in the last 24 hours"), "could not be read (KeyError)")
        self.assertNotIn("secret text", page)
        for title in ("Waits on you", "Who does what", "Health"):
            self.assertTrue(section(page, title))

    def test_write_never_raises(self) -> None:
        root = make_root()
        (root / ".sdlc" / "fleet.json").write_text("{not json")
        self.assertIs(fleet_status.write(root), False)
        self.assertIs(fleet_status.write(root / "nowhere"), False)
        bad = make_root()
        (bad / bus.ORCHESTRATOR).write_text("a file where the folder belongs")
        self.assertIs(fleet_status.write(bad), False)


if __name__ == "__main__":
    unittest.main()
