"""The feedback loop closes itself: failures, fleet prompts, resolved feedback, windows, mission metrics, version drift."""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import drift  # noqa: E402
import record  # noqa: E402
import reflect  # noqa: E402


class FailureTests(unittest.TestCase):
    def failure(self, tool: str, tool_input: dict) -> dict | None:
        return record.from_event({"hook_event_name": "PostToolUseFailure", "tool_name": tool, "tool_input": tool_input, "error": "Exit code 1", "cwd": "/x"})

    def test_a_failed_command_is_recorded_as_not_ok(self) -> None:
        row = self.failure("Bash", {"command": "uv run pytest -x"})
        self.assertEqual((row["kind"], row["sig"], row["ok"]), ("cmd", "uv run", False))

    def test_a_failed_skill_is_recorded_as_not_ok(self) -> None:
        row = self.failure("Skill", {"skill": "sdlc:check"})
        self.assertEqual((row["kind"], row["skill"], row["ok"]), ("skill", "sdlc:check", False))

    def test_the_failure_event_is_wired_to_record(self) -> None:
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["PostToolUseFailure"]
        matchers = [entry["matcher"] for entry in hooks if any("record.py" in h["command"] for h in entry["hooks"])]
        self.assertEqual(matchers, ["Skill|Bash"])


class FleetPromptTests(unittest.TestCase):
    def prompt(self, text: str, env: dict | None = None) -> dict | None:
        with unittest.mock.patch.dict(os.environ, env or {}):
            return record.from_event({"hook_event_name": "UserPromptSubmit", "prompt": text, "cwd": "/x", "session_id": "s"})

    def test_prompts_sent_by_the_fleet_are_tagged_fleet_not_human(self) -> None:
        for text in ("Fleet: new message for you; act on it, then /sdlc:save.", "Fleet orchestrator: base moved. Then continue.",
                     "You are fleet agent wake of epic e. Start with /sdlc:init.", "You are the orchestrator of epic e at /r. Run /sdlc:orchestrate"):
            row = self.prompt(text)
            self.assertEqual((row["kind"], row["by"]), ("intent", "fleet"), text)

    def test_a_human_prompt_stays_human(self) -> None:
        self.assertEqual(self.prompt("boot the service")["by"], "human")

    def test_rows_inside_a_fleet_name_their_agent_and_epic(self) -> None:
        row = self.prompt("boot the service", {"SDLC_AGENT_NAME": "wake", "SDLC_EPIC": "e1"})
        self.assertEqual((row["agent"], row["epic"]), ("wake", "e1"))
        self.assertNotIn("agent", self.prompt("boot the service", {"SDLC_AGENT_NAME": "", "SDLC_EPIC": ""}))


class ResolvedFeedbackTests(unittest.TestCase):
    def setUp(self) -> None:
        patch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()})
        patch.start()
        self.addCleanup(patch.stop)

    def listed(self, show_all: bool = False) -> list[dict]:
        return reflect.summary([], reflect.read("feedback"), show_all=show_all)["feedback"]

    def test_resolving_an_entry_closes_it_and_keeps_its_reference(self) -> None:
        record.feedback(["wake fails on busy", "fleet"])
        record.feedback(["disk full", "fleet"])
        first = self.listed()[0]["id"]
        self.assertIn("resolved", record.resolve([first, "PR #9"]))
        self.assertEqual([f["text"] for f in self.listed()], ["disk full"])
        every = {f["text"]: f.get("resolved_by") for f in self.listed(show_all=True)}
        self.assertEqual(every, {"wake fails on busy": "PR #9", "disk full": None})

    def test_an_unknown_id_writes_nothing(self) -> None:
        record.feedback(["x"])
        self.assertIn("no feedback", record.resolve(["deadbeef", "PR #1"]))
        self.assertEqual(len(reflect.read("feedback")), 1)

    def test_resolution_rows_are_not_listed_as_feedback(self) -> None:
        record.feedback(["x"])
        record.resolve([self.listed()[0]["id"], "abc1234"])
        self.assertEqual([f["kind"] for f in reflect.read("feedback")], ["feedback", "resolution"])
        self.assertEqual(self.listed(show_all=True)[0]["resolved_by"], "abc1234")
        self.assertEqual(len(self.listed(show_all=True)), 1)


def stamp(days_ago: float) -> str:
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days_ago)).isoformat(timespec="seconds")


class WindowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = Path(tempfile.mkdtemp())
        patch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": str(self.data)})
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, rows: list[dict]) -> None:
        (self.data / "usage.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def test_the_window_is_in_days_not_in_records(self) -> None:
        self.write([{"kind": "cmd", "ts": stamp(d), "sig": f"c{d}"} for d in (30, 8, 2, 1, 0.1)])
        self.assertEqual([r["sig"] for r in reflect.read("usage", days=3)], ["c2", "c1", "c0.1"])
        self.assertEqual(len(reflect.read("usage", days=60)), 5, "a wide window is not cut at the old 5,000 record tail")

    def test_the_default_window_is_a_week(self) -> None:
        self.write([{"kind": "cmd", "ts": stamp(d), "sig": "x"} for d in (20, 3)])
        with unittest.mock.patch.object(sys, "argv", ["reflect.py"]), unittest.mock.patch("builtins.print") as shown:
            reflect.main()
        self.assertEqual(json.loads(shown.call_args[0][0])["window"]["records"], 1)

    def test_summary_splits_by_fleet_cwd(self) -> None:
        rows = [{"kind": "skill", "skill": "sdlc:save", "ts": stamp(0), "cwd": "atlas", "by": "model", "ok": True},
                {"kind": "skill", "skill": "sdlc:save", "ts": stamp(0), "cwd": "atlas", "by": "model", "ok": False},
                {"kind": "intent", "text": "go", "ts": stamp(0), "cwd": "atlas", "by": "human"},
                {"kind": "intent", "text": "Fleet: x", "ts": stamp(0), "cwd": "atlas", "by": "fleet"},
                {"kind": "cmd", "sig": "git status", "ts": stamp(0), "cwd": "sdlc", "by": "model", "ok": True}]
        fleets = reflect.summary(rows, [])["fleets"]
        self.assertEqual(fleets["atlas"], {"records": 4, "human": 1, "fleet": 1, "model": 2, "failures": 1, "skills": [["sdlc:save", 2]]})
        self.assertEqual(fleets["sdlc"]["records"], 1)

    def test_a_timestamp_without_a_timezone_is_dropped_not_a_crash(self) -> None:
        self.write([{"kind": "cmd", "ts": "2026-01-01T00:00:00", "sig": "x"}, {"kind": "cmd", "ts": stamp(0), "sig": "y"}])
        self.assertEqual([r["sig"] for r in reflect.read("usage", days=3)], ["y"])

    def test_a_bad_days_value_falls_back_to_the_default(self) -> None:
        self.write([{"kind": "cmd", "ts": stamp(1), "sig": "x"}])
        for argv in (["reflect.py", "--days", "abc"], ["reflect.py", "--days"]):
            with unittest.mock.patch.object(sys, "argv", argv), unittest.mock.patch("builtins.print") as shown:
                self.assertEqual(reflect.main(), 0)
            self.assertEqual(json.loads(shown.call_args[0][0])["days"], reflect.DAYS)

    def test_a_fleet_filter_keeps_only_its_rows(self) -> None:
        rows = [{"kind": "cmd", "ts": stamp(0), "cwd": "a", "sig": "x"}, {"kind": "cmd", "ts": stamp(0), "cwd": "b", "sig": "y"}]
        self.assertEqual([r["cwd"] for r in reflect.only_fleet(rows, "b")], ["b"])
        self.assertEqual(len(reflect.only_fleet(rows, None)), 2)


def at(minutes: float, **row) -> dict:
    return {"ts": (dt.datetime(2026, 12, 10, tzinfo=dt.timezone.utc) + dt.timedelta(minutes=minutes)).isoformat(), **row}


class MissionMetricTests(unittest.TestCase):
    rows = [
        at(0, kind="intent", by="fleet", agent="wake", text="Fleet: new message"),
        at(1, kind="pr", event="open", agent="wake", url="u1"),
        at(5, kind="status", agent="wake", status="blocked"),
        at(15, kind="intent", by="human", agent="wake", text="go on"),
        at(20, kind="intent", by="fleet", agent="wake", text="Fleet: again"),
        at(41, kind="skill", by="model", agent="wake", skill="sdlc:pr", args="done", ok=True),
        at(50, kind="pr", event="open", agent="trust", url="u2"),
        at(60, kind="status", agent="trust", status="blocked"),
        at(64, kind="status", agent="trust", status="in-progress"),
        at(70, kind="skill", by="model", agent="trust", skill="sdlc:pr", args="done", ok=True),
        at(80, kind="intent", by="human", text="no agent: a human outside any fleet"),
    ]

    def test_metrics(self) -> None:
        m = reflect.mission(self.rows)
        self.assertEqual(m["merged_prs"], 2)
        self.assertEqual(m["human_interventions"], 1, "only prompts typed inside a fleet agent's session")
        self.assertEqual(m["interventions_per_merged_pr"], 0.5)
        self.assertEqual(m["blocked_on_human_minutes"], {"wake": 10.0, "trust": 4.0})
        self.assertEqual(m["wakes_per_agent"], {"wake": 2})
        self.assertEqual(m["pr_open_to_merge_minutes"], {"median": 30.0, "each": [40.0, 20.0]})

    def test_no_merged_pr_gives_no_ratio_not_a_division_error(self) -> None:
        m = reflect.mission([at(0, kind="intent", by="human", agent="a", text="x")])
        self.assertIsNone(m["interventions_per_merged_pr"])
        self.assertEqual(m["pr_open_to_merge_minutes"], {"median": None, "each": []})

    def test_a_blocked_status_outside_a_fleet_has_no_agent_and_is_ignored(self) -> None:
        m = reflect.mission([at(0, kind="status", status="blocked"), at(5, kind="intent", by="human", text="x")])
        self.assertEqual(m["blocked_on_human_minutes"], {})

    def test_one_blocked_spell_counts_once_however_many_saves_it_had(self) -> None:
        rows = [at(0, kind="status", agent="a", status="blocked"), at(3, kind="status", agent="a", status="blocked"),
                at(6, kind="status", agent="a", status="blocked: waiting"), at(10, kind="intent", by="human", agent="a", text="go")]
        self.assertEqual(reflect.mission(rows)["blocked_on_human_minutes"], {"a": 10.0})

    def test_repeat_done_runs_and_sessions_outside_a_fleet_are_not_extra_merges(self) -> None:
        done = dict(kind="skill", skill="sdlc:pr", args="done", ok=True, by="model")
        rows = [at(0, kind="pr", event="open", agent="a", url="u"), at(5, agent="a", **done), at(6, agent="a", **done), at(7, **done)]
        m = reflect.mission(rows)
        self.assertEqual((m["merged_prs"], m["pr_open_to_merge_minutes"]["each"]), (1, [5.0]))

    def test_status_and_pr_rows_carry_cwd_so_a_fleet_filter_keeps_them(self) -> None:
        data = tempfile.mkdtemp()
        (Path(data) / "telemetry.on").touch()
        with unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": data, "SDLC_AGENT_NAME": "a"}):
            record.on_status("blocked", "none")
            record.on_pr("https://github.com/o/r/pull/1")
            rows = reflect.only_fleet(reflect.read("usage"), os.path.basename(os.getcwd()))
        self.assertEqual(len(rows), 2)

    def test_summary_carries_the_metrics(self) -> None:
        self.assertEqual(reflect.summary(self.rows, [])["mission"]["merged_prs"], 2)

    def test_a_status_report_is_recorded_for_the_metrics(self) -> None:
        data = tempfile.mkdtemp()
        env = {"SDLC_DATA_DIR": data, "SDLC_AGENT_NAME": "wake", "SDLC_EPIC": "e"}
        with unittest.mock.patch.dict(os.environ, env):
            record.on_status("blocked", "none")
            (Path(data) / "telemetry.on").touch()
            record.on_status("blocked", "none")
            record.on_pr("https://github.com/o/r/pull/1")
            rows = reflect.read("usage")
        self.assertEqual([(r["kind"], r.get("status") or r.get("event"), r["agent"]) for r in rows], [("status", "blocked", "wake"), ("pr", "open", "wake")])


class VersionTests(unittest.TestCase):
    def test_version_and_changelog_agree(self) -> None:
        version = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())["version"]
        self.assertNotEqual(version, "0.1.0")
        changelog = (ROOT / "CHANGELOG.md").read_text()
        self.assertIn(f"## {version}", changelog)
        for n in range(1, 9):
            self.assertIn(f"PR {n},", changelog)

    def git(self, cwd: Path, *args: str) -> str:
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout

    def pair(self) -> tuple[Path, Path]:
        base = Path(tempfile.mkdtemp())
        origin, clone = base / "origin", base / "clone"
        self.git(base, "init", "-q", "-b", "main", str(origin))
        self.git(origin, "commit", "-q", "--allow-empty", "-m", "one")
        self.git(base, "clone", "-q", str(origin), str(clone))
        return origin, clone

    def test_a_current_checkout_says_nothing(self) -> None:
        _, clone = self.pair()
        self.assertEqual(drift.behind(clone), 0)
        self.assertIsNone(drift.line(clone))

    def test_a_checkout_behind_its_origin_says_how_far(self) -> None:
        origin, clone = self.pair()
        for name in ("two", "three"):
            self.git(origin, "commit", "-q", "--allow-empty", "-m", name)
        self.git(clone, "fetch", "-q")
        self.assertEqual(drift.behind(clone), 2)
        self.assertIn("2 commits behind", drift.line(clone))

    def test_a_folder_inside_someone_elses_repo_is_not_judged(self) -> None:
        _, clone = self.pair()
        inner = clone / "cache" / "plugin"
        inner.mkdir(parents=True)
        self.assertIsNone(drift.behind(inner))

    def test_no_upstream_or_not_a_repo_is_silent(self) -> None:
        self.assertIsNone(drift.line(Path(tempfile.mkdtemp())))
        base = Path(tempfile.mkdtemp())
        self.git(base, "init", "-q", "-b", "main")
        self.assertIsNone(drift.line(base))

    def test_the_background_fetch_runs_at_most_once_an_hour(self) -> None:
        _, clone = self.pair()
        with unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()}), unittest.mock.patch("subprocess.Popen") as popen:
            drift.refresh(clone)
            drift.refresh(clone)
        self.assertEqual(popen.call_count, 1)


if __name__ == "__main__":
    unittest.main()
