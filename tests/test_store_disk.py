"""Disk as a gate and a metric. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import collections
import json
import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import test_0hermetic  # noqa: F401  (HOME is a scratch folder, also when this module runs alone)
from test_store_worktree import Hermetic, clone_of, make_fleet

import fleet  # noqa: E402
import fleet_disk  # noqa: E402
import fleetpatch  # noqa: E402

Usage = collections.namedtuple("Usage", "total used free")
GB = 1024 ** 3


def disk(free_gb: float):
    return unittest.mock.patch.object(fleet_disk.shutil, "disk_usage", return_value=Usage(100 * GB, 0, int(free_gb * GB)))


def set_limits(root: Path, limits: dict) -> None:
    path = root / ".sdlc" / "fleet.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "limits": limits}))


class Du(unittest.TestCase):
    def test_reports_each_agent_the_shared_parts_and_the_total(self) -> None:
        root = make_fleet()
        (clone_of(root, "a") / "big").write_text("x" * 200_000)
        report = fleet_disk.du(root)
        self.assertGreaterEqual(report["agents"]["a"]["bytes"], 200_000)
        self.assertLess(report["agents"]["b"]["bytes"], 100_000)
        self.assertGreater(report["shared"]["repos"], 0)
        self.assertGreaterEqual(report["total_bytes"], report["agents"]["a"]["bytes"] + report["shared"]["repos"])
        self.assertIn("free", report)


class Gate(Hermetic):
    def test_below_20_gb_free_by_default_refuses_and_names_what_can_be_freed(self) -> None:
        root = make_fleet()
        set_limits(root, {})
        with disk(19):
            text = fleet_disk.refusal(root)
        self.assertIn("19", text)
        self.assertIn("20", text)
        self.assertIn("fleet.py du", text)
        with disk(21):
            self.assertIsNone(fleet_disk.refusal(root))

    def test_unreadable_free_space_or_a_nonsense_limit_refuses(self) -> None:
        root = make_fleet()
        set_limits(root, {})
        with unittest.mock.patch.object(fleet_disk.shutil, "disk_usage", side_effect=OSError("no")):
            self.assertIn("cannot read", fleet_disk.refusal(root))
        set_limits(root, {"free_gb": "lots"})
        with disk(5):
            self.assertIsNotNone(fleet_disk.refusal(root))

    def test_disk_gb_caps_the_fleet(self) -> None:
        root = make_fleet()
        set_limits(root, {"free_gb": 0, "disk_gb": 0.000001})
        self.assertIn("disk_gb", fleet_disk.refusal(root))

    def test_no_launch_path_starts_a_session_on_a_full_disk(self) -> None:
        root = make_fleet()
        set_limits(root, {})
        with disk(1), unittest.mock.patch.object(fleet.subprocess, "run") as ran, fleetpatch.patch("session_state", return_value="absent"), \
                fleetpatch.patch("start_watch"):
            self.assertEqual(fleet.launch(root, ["a", "--run"]), 2)
            self.assertEqual(fleet.launch_new(root, ["a"], run=True), [])
            self.assertEqual(fleet.up(root, run=True)["orchestrator"], "refused")
        self.assertFalse(any("claude" in str(c) for c in ran.call_args_list))


class Refused(Hermetic):
    def tick(self, root: Path, free_gb: float) -> dict:
        with disk(free_gb), fleetpatch.patch("session_state", return_value="absent"), fleetpatch.patch("listed_sessions", return_value=[]), \
                fleetpatch.patch("start_watch"), fleetpatch.patch("base_moved", return_value=None), fleetpatch.patch("prune", return_value={}), \
                fleetpatch.patch("tell_owner") as told, unittest.mock.patch.object(fleet.subprocess, "run", return_value=unittest.mock.Mock(returncode=1, stdout="")):
            step = fleet.orchestrate(root, run=True)
        self.told += sum("launch refused" in c.args[1] for c in told.call_args_list)
        return step

    def test_an_unattended_refusal_is_in_the_result_and_the_owner_hears_it_once_per_episode(self) -> None:
        root, self.told = make_fleet(), 0
        set_limits(root, {})
        self.assertIn("launch refused", self.tick(root, 1)["launch_refused"])
        self.assertIn("launch refused", self.tick(root, 1)["launch_refused"])
        self.assertEqual(self.told, 1)
        self.assertNotIn("launch_refused", self.tick(root, 60))
        self.tick(root, 1)
        self.assertEqual(self.told, 2, "a new episode is said again")


class Watcher(unittest.TestCase):
    def test_warns_once_before_it_gets_tight_and_again_after_recovery(self) -> None:
        root = make_fleet()
        set_limits(root, {})
        with disk(25):
            self.assertIn("25", fleet_disk.warning(root))
            self.assertIsNone(fleet_disk.warning(root))
        with disk(60):
            self.assertIsNone(fleet_disk.warning(root))
        with disk(25):
            self.assertIsNotNone(fleet_disk.warning(root))


class Telemetry(unittest.TestCase):
    def test_bytes_per_agent_and_bytes_freed_are_logged_when_telemetry_is_on(self) -> None:
        root, data = make_fleet(), Path(tempfile.mkdtemp())
        (data / "telemetry.on").write_text("")
        with unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": str(data)}):
            fleet_disk.log_usage(root)
            fleet_disk.log_freed(root, "a", 1234, "worktree")
        rows = [json.loads(line) for line in (data / "usage.jsonl").read_text().splitlines()]
        self.assertEqual({r["agent"] for r in rows if r["kind"] == "disk"}, {"a", "b"})
        self.assertEqual([(r["epic"], r["bytes"]) for r in rows if r["kind"] == "freed"], [("epic", 1234)])


if __name__ == "__main__":
    unittest.main()
