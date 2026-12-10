"""fleet.py is split into modules under 300 lines; every name stays importable from fleet. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import fleet  # noqa: E402

MODULES = ("fleet_core", "fleet_sessions", "fleet_clean", "fleet_launch", "fleet_waves", "fleet_watch", "fleet_view", "fleet_lifecycle")
PUBLIC = (
    "STARTED",
    "EXISTS",
    "RUNNING",
    "_load",
    "_store",
    "find_root",
    "load_fleet",
    "repo_dir",
    "read_status",
    "_merged_marker",
    "PR_URL",
    "merged_on_github",
    "gh_out",
    "pr_is_open",
    "pr_merged_by_url",
    "pr_merged_by_branch",
    "deps",
    "classify",
    "waves",
    "sessions_file",
    "listed_sessions",
    "session_name",
    "session_id",
    "alive",
    "row_of",
    "session_row",
    "STUCK_SECONDS",
    "WAKEABLE",
    "RECOVERABLE",
    "jobs_dir",
    "quiet_seconds",
    "session_state",
    "stop_and_wait",
    "session_cwd",
    "session_flags",
    "lacks_job_record",
    "wake_command",
    "wake_now",
    "is_duplicate",
    "prune_victims",
    "CLEAN_DEFAULT",
    "clean_names",
    "tree_bytes",
    "holds_work",
    "leftovers",
    "human",
    "clean_clone",
    "clean_retired",
    "prune",
    "shared_flag",
    "PERMISSION_MODES",
    "model_flags",
    "start_contract",
    "merge_rule",
    "launch_command",
    "agent_env",
    "orchestrator_command",
    "PUBLISH_REMOTES",
    "add_publish_remote",
    "publish_remote",
    "clone",
    "SDLC_RULES",
    "GATED_RULES",
    "managed_rules",
    "pin_settings",
    "write_settings",
    "SHARED",
    "SHARED_README",
    "ROOT_GITIGNORE",
    "shared_dir",
    "seed_shared",
    "init",
    "prepare",
    "launch",
    "retired_file",
    "retired",
    "held_file",
    "held",
    "parked",
    "known_agent",
    "pause",
    "resume",
    "refuse_held",
    "active",
    "launched_file",
    "LAUNCH_GRACE",
    "recently_launched",
    "is_lost",
    "launch_new",
    "pr_merged",
    "landed",
    "wake_reasons",
    "wake_waiting",
    "base_sha",
    "base_moved",
    "orchestrate",
    "snapshot",
    "wait_for_change",
    "status_report",
    "session_label",
    "contains_base",
    "behind_base",
    "order_rebase",
    "WATCH_INTERVAL",
    "STALL_SECONDS",
    "tell_owner",
    "stall_alarms",
    "watch_signature",
    "watch_step",
    "watch_tick",
    "log_watch_error",
    "watch",
    "watcher_alive",
    "start_watch",
    "up",
    "wake_active",
    "fanout",
    "wake",
    "report",
    "agent_row",
    "agents_table",
    "view",
    "ide",
    "git_out",
    "landed_on",
    "unpushed",
    "retire_plan",
    "retire_run",
    "retire",
    "backup_work",
    "reset_run",
    "relaunch",
    "RENAMED",
    "unrenamable",
    "rename_run",
    "rename",
    "reset",
    "dispatch",
    "bootstrap",
    "epic_name",
    "main",
)


class Split(unittest.TestCase):
    def test_every_module_is_under_300_lines(self) -> None:
        for name in ("fleet", *MODULES):
            path = ROOT / "scripts" / f"{name}.py"
            self.assertTrue(path.exists(), name)
            self.assertLess(len(path.read_text().splitlines()), 300, name)

    def test_fleet_still_exports_every_name(self) -> None:
        missing = [n for n in PUBLIC if not hasattr(fleet, n)]
        self.assertEqual(missing, [])

    def test_each_function_lives_in_exactly_one_module(self) -> None:
        owners = {}
        for name in MODULES:
            module = __import__(name)
            for attr, value in vars(module).items():
                if callable(value) and getattr(value, "__module__", None) == name:
                    self.assertNotIn(attr, owners, f"{attr} in {name} and {owners.get(attr)}")
                    owners[attr] = name
        self.assertIn("orchestrate", owners)

    def test_command_line_is_unchanged(self) -> None:
        cwd = Path(tempfile.mkdtemp())
        env = {"PATH": "/usr/bin:/bin", "HOME": str(cwd)}
        out = subprocess.run([sys.executable, str(ROOT / "scripts/fleet.py"), "init", "--help"], cwd=cwd, text=True, capture_output=True, env=env)
        self.assertEqual(out.returncode, 0)
        self.assertIn("usage: fleet.py init", out.stdout)
        out = subprocess.run([sys.executable, str(ROOT / "scripts/fleet.py"), "waves"], cwd=cwd, text=True, capture_output=True, env=env)
        self.assertIn("no .sdlc/fleet.json found", out.stdout)
        self.assertEqual(out.returncode, 2)


if __name__ == "__main__":
    unittest.main()
