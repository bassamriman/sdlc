"""The owner's status page, orchestrator/status.md: built from disk, readable later, never a half page. Python 3.9+."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "scripts")]  # so the module also runs on its own

import bus
import fleet_status
import test_0hermetic  # noqa: F401  (HOME and the claude CLI are stubbed)
from test_fleet_slices import clone_dir, make_root


def build(root: Path, listing=()) -> str:
    """One write with the session listing answered by the test; returns the page."""
    with unittest.mock.patch.object(fleet_status, "listing_or_none", return_value=None if listing is None else list(listing)):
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


ORCH = bus.ORCHESTRATOR


def put(root: Path, name: str, content, at: float | None = None) -> None:
    path = root / ORCH / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    if at:
        os.utime(path, (at, at))


def saved(root: Path, status: str, at: float | None = None, name: str = "api") -> None:
    path = clone_dir(root, name) / "context.md"
    path.write_text(f"**Status**: {status}\n")
    if at:
        os.utime(path, (at, at))


def row(root: Path, sid: str = "abcdef123456", **fields) -> dict:
    return {"sessionId": sid, "name": "sdlc/epic/api", "status": "idle", "state": "blocked", **fields}


def stamp(at: float) -> str:
    return dt.datetime.fromtimestamp(at).astimezone().strftime("%Y-%m-%d %H:%M")


def waits(root: Path, listing=()) -> str:
    return section(build(root, listing), "Waits on you")


class Waits(unittest.TestCase):
    def test_nothing_waits(self) -> None:
        self.assertEqual(waits(make_root()), "Nothing.")

    def test_an_untrusted_folder_names_its_agent_and_the_owners_command(self) -> None:
        root = make_root()
        folder = str((root / "api" / "api").resolve())
        put(root, "untrusted.json", [folder], at=1_700_000_000)
        text = waits(root)
        self.assertIn(stamp(1_700_000_000), text)
        self.assertIn("api", text)
        self.assertIn("fleet.py trust --run", text)
        self.assertIn("your own terminal", text)

    def test_a_refused_launch_shows_the_refusal(self) -> None:
        root = make_root()
        put(root, "launch.refused", "launch refused: 3 GB free, under the 20 GB floor", at=1_700_000_000)
        self.assertIn("launch refused: 3 GB free, under the 20 GB floor", waits(root))

    def test_a_stall_gives_one_command_and_keeps_the_time_it_was_first_seen(self) -> None:
        root = make_root()
        put(root, "stalls.json", {"api": "abcdef123456:permission prompt: rm secret", ORCH: "stuck:99999999zz"})
        first = waits(root)
        self.assertIn("claude attach abcdef12", first)
        self.assertIn("fleet.py wake orchestrator --force-restart --run", first)
        self.assertNotIn("secret", first)
        since = data(root)["since"]
        put(root, "stalls.json", {"api": "abcdef123456:permission prompt: rm secret", ORCH: "stuck:99999999zz"})
        waits(root)
        self.assertEqual(data(root)["since"], since)

    def test_an_agent_blocked_at_a_gate_asks_one_question(self) -> None:
        root = make_root()
        saved(root, "blocked:push", at=1_700_000_000)
        text = waits(root, [row(root)])
        self.assertEqual(text.count("api"), 1)  # the saved status explains the session: one line, not two
        self.assertIn(stamp(1_700_000_000), text)
        self.assertIn("push", text)
        self.assertIn("claude attach abcdef12", text)

    def test_a_session_that_ended_its_turn_waiting(self) -> None:
        root = make_root()
        saved(root, "in-progress")
        text = waits(root, [row(root)])
        self.assertIn("api: ended its turn waiting", text)
        self.assertIn("claude attach abcdef12", text)
        self.assertNotIn("decision", text)

    def test_a_saved_status_that_explains_the_wait_adds_no_line(self) -> None:
        for status in ("pr-open", "done", "blocked"):
            root = make_root()
            saved(root, status)
            self.assertEqual(waits(root, [row(root)]), "Nothing.", status)

    def test_rows_without_a_state_or_with_an_unknown_one_add_nothing_and_remove_nothing(self) -> None:
        root = make_root()
        saved(root, "in-progress")
        put(root, "launch.refused", "launch refused: no room")
        bare = {k: v for k, v in row(root).items() if k != "state"}
        for listing in ([bare], [row(root, state="pondering")], [row(root, state=None)], [row(root, state=7)],
                        [row(root, status="busy")], ["not a row", {}]):
            text = waits(root, listing)
            self.assertIn("launch refused", text, listing)
            self.assertNotIn("ended its turn", text, listing)
            self.assertNotIn("could not", text, listing)

    def test_a_failed_listing_is_said(self) -> None:
        self.assertEqual(waits(make_root(), None), "sessions could not be listed")

    def test_oldest_first(self) -> None:
        root = make_root()
        saved(root, "blocked:push", at=1_700_000_000)
        put(root, "launch.refused", "launch refused: no room", at=1_600_000_000)
        put(root, "untrusted.json", [str(root)], at=1_800_000_000)
        text = waits(root)
        self.assertLess(text.index("launch refused"), text.index("push gate"))
        self.assertLess(text.index("push gate"), text.index("trust --run"))

    def test_one_unreadable_source_leaves_the_others(self) -> None:
        root = make_root()
        put(root, "launch.refused", "launch refused: no room")
        put(root, "stalls.json", "[1, 2]")
        text = waits(root)
        self.assertIn("launch refused", text)
        self.assertIn("stalls could not be read", text)


def ledger(root: Path, count: int, hours_ago: float = 1) -> None:
    now = dt.datetime.now(dt.timezone.utc)  # noqa: UP017 (Python 3.9)
    seen = {f"o/api#{n}": {"url": f"https://github.com/o/api/pull/{n}", "number": n, "agent": "api",
                           "merged_at": (now - dt.timedelta(hours=hours_ago, minutes=count - n)).strftime("%Y-%m-%dT%H:%M:%SZ")}
            for n in range(1, count + 1)}
    put(root, "merges.json", {"tips": {}, "seen": seen})


def merged(root: Path) -> str:
    return section(build(root), "Merged in the last 24 hours")


class Merged(unittest.TestCase):
    def test_number_agent_time_and_link_newest_first(self) -> None:
        root = make_root()
        ledger(root, 2)
        lines = merged(root).splitlines()
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[0], r"#2 · api · \d{4}-\d\d-\d\d \d\d:\d\d \S+ · https://github.com/o/api/pull/2$")

    def test_ten_lines_then_the_rest_as_a_count(self) -> None:
        root = make_root()
        ledger(root, 13)
        lines = merged(root).splitlines()
        self.assertEqual((len(lines), lines[-1]), (11, "and 3 more"))

    def test_a_ledger_with_nothing_recent_says_nothing(self) -> None:
        root = make_root()
        ledger(root, 1, hours_ago=30)
        self.assertEqual(merged(root), "Nothing.")

    def test_without_a_list_of_merges_it_is_not_shown_as_empty(self) -> None:
        self.assertEqual(merged(make_root()), "the list of merges is not available yet")
        root = make_root()
        ledger(root, 1)
        with unittest.mock.patch.dict(sys.modules, {"merges": None}):
            self.assertEqual(merged(root), "the list of merges is not available yet")


if __name__ == "__main__":
    unittest.main()
