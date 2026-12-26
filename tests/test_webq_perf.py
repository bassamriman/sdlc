"""The perf step of check: runs only for front-end changes, and a budget with no measurement is red."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import fixtures
from test_check_bounds import gone

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
ENV = {**{k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}, "SDLC_DATA_DIR": tempfile.mkdtemp()}
BUDGETS = {"lcp_ms": 2500, "cls": 0.1}
GOOD = "echo '{\"lcp_ms\": 1200, \"cls\": 0.02}'"


def build_repo(folder: Path) -> None:
    """One commit, .sdlc ignored, the base recorded by state.py as a session would."""
    git = lambda *a: subprocess.run(["git", *a], cwd=folder, check=True, capture_output=True)
    git("init", "-q", "-b", "main"), git("config", "user.email", "t@t.t"), git("config", "user.name", "t")
    (folder / "a.txt").write_text("a\n")
    git("add", "."), git("commit", "-qm", "init")
    (folder / ".git" / "info" / "exclude").write_text(".sdlc/\n")
    (folder / ".sdlc").mkdir()
    subprocess.run([sys.executable, str(SCRIPTS / "state.py"), "base"], cwd=folder, check=True, capture_output=True, env=ENV)


class PerfRepo(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        fixtures.copy_of("webq_perf.repo", build_repo, self.dir)

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.dir, check=True, capture_output=True, text=True).stdout

    def script(self, name: str, *args: str):
        return subprocess.run([sys.executable, str(SCRIPTS / name), *args], cwd=self.dir, capture_output=True, text=True, env=ENV)

    def stack(self, perf: str | None, budgets: object = None) -> None:
        stack = {"pack": "t", "commands": {"test": "echo ok", "perf": perf}, "check": ["test"]}
        (self.dir / ".sdlc" / "stack.json").write_text(json.dumps(stack if budgets is None else {**stack, "budgets": budgets}))

    def touch(self, name: str, body: str = "x\n") -> None:
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)

    def check(self, perf: str | None, budgets: object = None, changed: str = "page.html"):
        self.stack(perf, budgets)
        self.touch(changed)
        return self.script("check.py")


class PerfCheckTests(PerfRepo):
    def test_perf_does_not_run_when_no_front_end_file_changed(self) -> None:
        out = self.check("exit 1", changed="service.py")
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertNotIn("perf:", out.stdout)

    def test_a_failing_perf_command_blocks_like_a_red_test(self) -> None:
        out = self.check("exit 1")
        self.assertEqual(out.returncode, 1)
        self.assertIn("FAIL perf", out.stdout)
        self.assertNotIn("GREEN", out.stdout)

    def test_a_missing_perf_tool_is_a_failure(self) -> None:
        self.assertEqual(self.check("no-such-lighthouse").returncode, 1)

    def test_a_front_end_change_already_committed_on_the_branch_still_runs_perf(self) -> None:
        self.touch("page.html")
        self.git("add", "."), self.git("commit", "-qm", "page")
        self.stack("exit 1")
        self.assertEqual(self.script("check.py").returncode, 1)

    def test_perf_runs_when_the_base_is_unknown(self) -> None:
        self.script("state.py", "unset", "base_sha")
        self.assertEqual(self.check("exit 1", changed="service.py").returncode, 1)

    def test_metrics_within_budget_are_green(self) -> None:
        out = self.check(GOOD, BUDGETS)
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertIn("PASS perf", out.stdout)

    def test_the_worst_reported_route_is_held_to_the_budget(self) -> None:
        out = self.check(GOOD + "; echo '{\"route\": \"/slow\", \"lcp_ms\": 4000, \"cls\": 0}'", BUDGETS)
        self.assertEqual(out.returncode, 1)
        self.assertIn("lcp_ms 4000 over budget 2500", out.stdout)

    def test_a_budgeted_metric_nobody_reported_is_red(self) -> None:
        out = self.check("echo '{\"lcp_ms\": 900}'", BUDGETS)
        self.assertEqual(out.returncode, 1)
        self.assertIn("cls not reported", out.stdout)

    def test_malformed_budgets_are_red(self) -> None:
        for budgets in ({"lcp_ms": "fast"}, ["lcp_ms"]):
            self.assertEqual(self.check(GOOD, budgets).returncode, 1, budgets)

    def test_no_perf_command_says_skip_and_stays_green(self) -> None:
        out = self.check(None, BUDGETS)
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertIn("SKIP perf", out.stdout)


class PerfTimeoutTests(PerfRepo):
    # the sleep is the shell's child, so killing only the shell would leave it running; "finished" appears only if it ended by itself
    SLOW = "sleep 60; touch .sdlc/finished"

    def timed(self, timeout: object, command: str):
        self.stack(command)
        path = self.dir / ".sdlc" / "stack.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "perf_timeout_s": timeout}))
        self.touch("page.html")
        began = time.monotonic()
        return self.script("check.py"), time.monotonic() - began

    def test_a_perf_command_over_its_timeout_is_red_and_says_so(self) -> None:
        out, _ = self.timed(1, self.SLOW)
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("timed out after 1s (perf_timeout_s)", out.stdout)
        self.assertNotIn("GREEN", out.stdout)
        self.assertFalse((self.dir / ".sdlc" / "finished").exists(), "the check waited for the command to end by itself")

    # the child would live far past the limit and past every wait here, so only a kill makes it go
    LINGER = "sleep 90 & echo $! > .sdlc/child"

    def child(self) -> int:
        return int((self.dir / ".sdlc" / "child").read_text())

    def test_the_timeout_kills_the_commands_children(self) -> None:
        out, seconds = self.timed(5, self.LINGER + "; wait")
        self.assertIn("timed out", out.stdout)
        self.assertLess(seconds, 45, "the check did not wait for the child to end by itself")
        self.assertTrue(gone(self.child()), "the child outlived the timeout")

    def test_a_child_left_in_the_background_does_not_hold_the_check(self) -> None:
        out, seconds = self.timed(15, self.LINGER + "; echo ok")
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertLess(seconds, 6)
        self.assertTrue(gone(self.child()), "a server left running would hold its port")

    def test_a_timeout_that_is_not_a_positive_number_is_red(self) -> None:
        for value in (0, -1, "300", True, None):
            out, _ = self.timed(value, "echo ok")
            self.assertEqual(out.returncode, 1, value)
            self.assertIn("perf_timeout_s must be a positive number", out.stdout)

    def test_measure_is_bounded_too(self) -> None:
        self.stack(self.SLOW)
        path = self.dir / ".sdlc" / "stack.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "perf_timeout_s": 1}))
        out = self.script("perf.py", "measure", "head")
        self.assertEqual(out.returncode, 1)
        self.assertIn("timed out after 1s", out.stdout)

    def test_an_explicit_command_is_measured_beside_an_unreadable_stack(self) -> None:
        for body in ("{not json", "[]", '{"commands": null}'):
            (self.dir / ".sdlc" / "stack.json").write_text(body)
            out = self.script("perf.py", "measure", "head", "--", GOOD)
            self.assertEqual(out.returncode, 0, body + out.stdout + out.stderr)

    def test_front_end_packs_declare_the_default_timeout(self) -> None:
        for name in ("typescript", "python-django-react"):
            self.assertEqual(json.loads((ROOT / "stacks" / f"{name}.json").read_text()).get("perf_timeout_s"), 300, name)


class ResponsivenessTests(PerfRepo):
    BOTH = {"tbt_ms": 200, "inp_ms": 200}

    def judged(self, row: dict, budgets: dict):
        return self.check(f"echo '{json.dumps(row)}'", budgets)

    def test_a_lab_run_is_judged_by_tbt_and_needs_no_inp(self) -> None:
        self.assertEqual(self.judged({"tbt_ms": 90}, self.BOTH).returncode, 0)
        out = self.judged({"tbt_ms": 350}, self.BOTH)
        self.assertEqual(out.returncode, 1)
        self.assertIn("tbt_ms 350 over budget 200", out.stdout)

    def test_field_data_is_judged_by_inp_and_needs_no_tbt(self) -> None:
        self.assertEqual(self.judged({"inp_ms": 150}, self.BOTH).returncode, 0)
        self.assertIn("inp_ms 450 over budget 200", self.judged({"inp_ms": 450}, self.BOTH).stdout)

    def test_both_sources_are_both_held(self) -> None:
        self.assertIn("inp_ms 450 over budget 200", self.judged({"tbt_ms": 10, "inp_ms": 450}, self.BOTH).stdout)

    def test_an_inp_only_budget_holds_a_lab_run_to_the_default_tbt(self) -> None:
        self.assertEqual(self.judged({"tbt_ms": 90}, {"inp_ms": 100}).returncode, 0)
        self.assertIn("tbt_ms 201 over budget 200", self.judged({"tbt_ms": 201}, {"inp_ms": 500}).stdout)

    def test_a_tbt_only_budget_holds_field_data_to_the_default_inp(self) -> None:
        self.assertIn("inp_ms 201 over budget 200", self.judged({"inp_ms": 201}, {"tbt_ms": 500}).stdout)

    def test_no_responsiveness_number_at_all_is_red(self) -> None:
        for budgets in (self.BOTH, {"inp_ms": 200}, {"tbt_ms": 200}):
            out = self.judged({"lcp_ms": 900}, budgets)
            self.assertEqual(out.returncode, 1, budgets)
            self.assertIn("responsiveness not reported", out.stdout)

    def test_a_responsiveness_value_that_is_not_a_number_is_red(self) -> None:
        out = self.judged({"tbt_ms": 10, "inp_ms": "n/a"}, self.BOTH)
        self.assertEqual(out.returncode, 1)
        self.assertIn("inp_ms reported as something other than a number", out.stdout)

    def test_responsiveness_is_not_judged_when_not_budgeted(self) -> None:
        self.assertEqual(self.judged({"lcp_ms": 900, "tbt_ms": 9000}, {"lcp_ms": 2500}).returncode, 0)


class DeltaTests(PerfRepo):
    def measure(self, label: str, command: str, *extra: str):
        return self.script("perf.py", "measure", label, *extra, "--", command)

    def base_clone(self) -> Path:
        clone = Path(tempfile.mkdtemp()) / "base"
        subprocess.run(["git", "clone", "-q", str(self.dir), str(clone)], check=True, capture_output=True)
        return clone

    def test_delta_reports_each_route_metric_against_the_base(self) -> None:
        self.assertEqual(self.measure("base", "echo '{\"route\": \"/\", \"lcp_ms\": 2000, \"cls\": 0.05}'", "--dir", str(self.base_clone())).returncode, 0)
        self.touch("page.html")
        self.measure("head", "echo '{\"route\": \"/\", \"lcp_ms\": 2300, \"cls\": 0.01}'")
        out = self.script("perf.py", "delta").stdout
        self.assertIn("/ lcp_ms 2000 -> 2300 (+300)", out)
        self.assertIn("/ cls 0.05 -> 0.01 (-0.04)", out)

    def test_a_lighthouse_report_is_read_as_metrics(self) -> None:
        report = {"requestedUrl": "http://localhost:3000/about", "audits": {
            "largest-contentful-paint": {"numericValue": 1800.4}, "cumulative-layout-shift": {"numericValue": 0.02},
            "total-blocking-time": {"numericValue": 90}}}
        self.touch(".sdlc/report.json", json.dumps(report, indent=2))
        self.measure("head", "cat .sdlc/report.json")
        self.assertIn("/about lcp_ms 1800 (no base)", self.script("perf.py", "delta").stdout)

    def test_numbers_measured_before_a_later_edit_are_not_reported(self) -> None:
        self.touch("page.html")
        self.assertEqual(self.measure("head", GOOD).returncode, 0)
        self.assertIn("lcp_ms 1200", self.script("perf.py", "delta").stdout)
        self.touch("page.html", "changed again\n")
        self.assertIn("not measured", self.script("perf.py", "delta").stdout)

    def test_a_failed_measurement_leaves_no_old_numbers_behind(self) -> None:
        self.assertEqual(self.measure("head", GOOD).returncode, 0)
        self.assertIn("lcp_ms 1200", self.script("perf.py", "delta").stdout)
        self.assertEqual(self.measure("head", "exit 3").returncode, 1)
        self.assertIn("not measured", self.script("perf.py", "delta").stdout)


    def test_repeated_runs_of_a_route_report_the_worst_value_as_the_gate_does(self) -> None:
        self.measure("head", "echo '{\"lcp_ms\": 3000}'; echo '{\"lcp_ms\": 900}'")
        self.assertIn("/ lcp_ms 3000", self.script("perf.py", "delta").stdout)

    def test_separate_arguments_keep_their_quoting(self) -> None:
        out = self.script("perf.py", "measure", "head", "--", "printf", "%s\n", '{"lcp_ms": 5, "route": "/a?x=1&y=2"}')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("/a?x=1&y=2 lcp_ms 5", self.script("perf.py", "delta").stdout)


class ImpactTests(PerfRepo):
    def impact(self) -> str:
        out = self.script("perf.py", "impact")
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip()

    def test_a_back_end_diff_has_no_user_visible_impact(self) -> None:
        self.touch("service.py")
        self.assertEqual(self.impact(), "User-visible impact: none (no front-end files changed)")

    def test_changed_seo_tags_are_named_and_unmeasured_numbers_say_so(self) -> None:
        self.touch("page.html", '<title>New</title>\n<link rel="canonical" href="/x">\n<p>body</p>\n')
        line = self.impact()
        self.assertIn("CWV and bundle: not measured", line)
        self.assertIn("SEO tags changed: canonical, title", line)

    def test_a_removed_tag_in_a_committed_change_counts(self) -> None:
        self.touch("page.html", '<meta name="robots" content="noindex">\n')
        self.git("add", "."), self.git("commit", "-qm", "page")
        self.script("state.py", "set", "base_sha", self.git("rev-parse", "HEAD").strip())
        self.touch("page.html", "<p>gone</p>\n")
        self.assertIn("robots", self.impact())

    def test_measured_deltas_are_on_the_line(self) -> None:
        self.touch("page.html", "<p>x</p>\n")
        self.script("perf.py", "measure", "head", "--", "echo '{\"lcp_ms\": 900, \"js_kb\": 140}'")
        line = self.impact()
        self.assertIn("/ js_kb 140 (no base); / lcp_ms 900 (no base)", line)
        self.assertIn("SEO tags changed: none", line)
        self.assertEqual(len(line.splitlines()), 1)

    def test_an_unknown_base_says_unknown(self) -> None:
        self.script("state.py", "unset", "base_sha")
        self.assertTrue(self.impact().startswith("User-visible impact: unknown"))

    def test_an_untracked_binary_or_broken_link_does_not_crash_the_line(self) -> None:
        (self.dir / "hero.png").write_bytes(b"<title>" * 10)
        (self.dir / "gone.html").symlink_to(self.dir / "nowhere")
        self.assertIn("SEO tags changed: none", self.impact())

    def test_wrap_and_pr_ask_for_the_line(self) -> None:
        for skill in ("wrap", "pr"):
            self.assertIn("perf.py\" impact", (ROOT / "skills" / skill / "SKILL.md").read_text(), skill)


class PackTests(unittest.TestCase):
    def test_front_end_packs_declare_perf_and_budgets(self) -> None:
        for name in ("typescript", "python-django-react"):
            pack = json.loads((ROOT / "stacks" / f"{name}.json").read_text())
            self.assertIn("perf", pack["commands"], name)
            self.assertEqual(pack["budgets"], {"lcp_ms": 2500, "cls": 0.1, "tbt_ms": 200, "inp_ms": 200}, name)


if __name__ == "__main__":
    unittest.main()
