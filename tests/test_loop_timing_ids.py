"""Scan rules keep one id whatever the message says, hook latency compares rows measured the same way, and rows name the plugin commit."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import hooktime  # noqa: E402
import record  # noqa: E402
import reflect  # noqa: E402
import scan  # noqa: E402


class RuleIdTests(unittest.TestCase):
    def test_two_functions_breaking_one_rule_share_its_id(self) -> None:
        self.assertEqual({scan.rule_name(f"{n}: {f} is {n} lines, limit 15; extract named steps") for n, f in ((20, "load"), (31, "save"))}, {"long-function"})

    def test_every_finding_the_scan_can_make_has_an_id(self) -> None:
        source = "def f(a: bool, b=[], c=1, d=2):\n" + "    x = 1\n" * 20 + "try:\n    pass\nexcept:\n    pass\n"
        found = scan.python_findings(source, is_test=False) + scan.comment_findings(
            ["# TODO later", "# previously a list", "# cannot work", "# x = load(y)"], "#") + scan.secret_findings(['password = "hunter2hunter2"'])
        self.assertEqual({scan.rule_name(item) for item in found}, {
            "long-function", "many-params", "bool-param", "mutable-default", "bare-except", "todo-no-ticket",
            "history-comment", "negative-comment", "commented-code", "secret-literal"})


class LatencyTests(unittest.TestCase):
    def rows(self, version: str, how: str, ms: float) -> list[dict]:
        return [{"kind": "hook", "hook": "guard", "v": version, "how": how, "ms": ms}] * 5

    def test_in_process_times_are_not_compared_with_whole_process_times(self) -> None:
        rows = self.rows("1.0", "process", 90) + self.rows("1.1", "dispatch", 3) + self.rows("1.2", "dispatch", 4)
        timing = reflect.hook_latency(rows)["hooks"]["guard"]
        self.assertEqual((timing["p95_ms"], timing["count"]), (4, 5))

    def test_the_newest_version_measured_the_other_way_is_no_baseline(self) -> None:
        timing = reflect.hook_latency(self.rows("1.0", "process", 90) + self.rows("1.1", "dispatch", 3))["hooks"]["guard"]
        self.assertEqual((timing["count"], timing["previous_cpu_ms"], timing["regressed"]), (5, None, False))

    def test_each_way_of_timing_says_which_it_is(self) -> None:
        data = tempfile.mkdtemp()
        (Path(data) / "telemetry.on").touch()
        with unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": data}):
            hooktime.timed("guard", lambda: 0)
            hooktime.write_row("PreToolUse", "Bash", None, 1.0, {"guard": [1.0, 1.0]})
            self.assertEqual([s.how for r in reflect.read("hooks") for s in reflect.samples(r)], ["process", "dispatch", "event"])


class ShaTests(unittest.TestCase):
    def test_rows_carry_the_plugin_commit(self) -> None:
        head = subprocess.run(["git", "rev-parse", "--short=12", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
        data = tempfile.mkdtemp()
        (Path(data) / "telemetry.on").touch()
        with unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": data}):
            self.assertEqual(record.append({"kind": "cmd"})["sha"], head)

    def test_a_copy_without_git_has_no_sha(self) -> None:
        self.assertIsNone(record.commit_of(Path(tempfile.mkdtemp())))


if __name__ == "__main__":
    unittest.main()
