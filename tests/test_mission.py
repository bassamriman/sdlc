"""Owner messages per merged PR, four ways, and the figures beside it."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import mission
import reflect

START = dt.datetime(2026, 12, 10, tzinfo=dt.timezone.utc)


def at(minutes: float, kind: str = "intent", **row) -> dict:
    return {"ts": (START + dt.timedelta(minutes=minutes)).isoformat(), "kind": kind, "epic": "e", **row}


def said(minute: float, agent: str | None = "api", text: str = "ok", sid: str = "s") -> dict:
    return at(minute, by="human", text=text, sid=sid, **({"agent": agent} if agent else {}))


def merged(minute: float, number: int, agent: str | None = "api", **fields) -> dict:
    row = at(minute, "merge", url=f"https://github.com/o/r/pull/{number}", merged_at=at(minute)["ts"], **fields)
    return {**row, **({"agent": agent} if agent else {})}


def command(minute: float, agent: str = "api") -> dict:
    return at(minute, "cmd", by="model", sig="git status", agent=agent)


def status(minute: float, value: str, agent: str = "api") -> dict:
    return at(minute, "status", status=value, agent=agent)


def ratios(rows: list[dict]) -> dict:
    return mission.mission(rows)["messages_per_merged_pr"]


class RatioTests(unittest.TestCase):
    def test_the_orchestrator_counts(self) -> None:
        found = mission.mission([merged(0, 1), merged(1, 2), merged(2, 3), said(3, "orchestrator")])
        self.assertEqual(found["messages_per_merged_pr"]["all messages"], 0.33)
        self.assertEqual(found["messages_per_merged_pr"]["to build agents only"], 0.0)

    def test_a_message_without_an_agent_is_counted_and_shown_apart(self) -> None:
        found = mission.mission([merged(0, 1), said(1, None), said(2)])
        self.assertEqual((found["owner_messages"], found["unidentified_messages"]), (2, 1))
        self.assertEqual(found["messages_per_merged_pr"]["all messages"], 2.0)

    def test_a_long_chat_with_a_build_agent_is_a_design_partner_but_never_the_orchestrator(self) -> None:
        for agent, partners, without in (("orchestrator", {}, 41.0), ("design", {"e/design": 41}, 0.0)):
            found = mission.mission([merged(0, 1), *(said(1, agent) for _ in range(41))])
            self.assertEqual((found["design_partners"], found["messages_per_merged_pr"]["without the partner chat"]), (partners, without))

    def test_backfill_counts_by_merged_at_and_only_inside_the_window(self) -> None:
        rows = [merged(0, 1, backfill=True), {**merged(100, 2), "merged_at": at(-100)["ts"]}, said(1)]
        self.assertEqual(mission.mission(rows, since=START)["merged_prs"], 1)

    def test_forty_messages_to_one_agent_are_not_yet_a_partner(self) -> None:
        self.assertEqual(mission.mission([merged(0, 1), *(said(1) for _ in range(40))])["design_partners"], {})

    def test_the_old_definition_counts_a_pr_done_run_and_what_it_used_to_call_the_owners(self) -> None:
        done = at(5, "skill", by="model", skill="sdlc:pr", args="done", ok=True, agent="api")
        rows = [at(0, "pr", event="open", url="u", agent="api"), done, done, said(1),
                {**said(2), "by": "notice"}, {**said(3, text="Scheduled check"), "by": "schedule"}, {**said(4, text="Fleet tick"), "by": "schedule"}]
        self.assertEqual(ratios(rows)["old definition"], 3.0)

    def test_one_url_is_one_merge_and_reverts_are_counted(self) -> None:
        found = mission.mission([merged(0, 1), merged(1, 1), merged(2, 2, revert=True)])
        self.assertEqual((found["merged_prs"], found["reverted_merges"]), (2, 1))

    def test_a_pr_done_run_is_not_a_merge(self) -> None:
        done = at(5, "skill", by="model", skill="sdlc:pr", args="done", ok=True, agent="api")
        self.assertEqual(mission.mission([done])["merged_prs"], 0)
        self.assertIsNone(ratios([done])["all messages"])

    def test_merges_of_silent_agents_and_repeated_machine_checks_are_read_right(self) -> None:
        check = "run the fleet check for this epic and report any agent that is stuck"
        rows = [merged(n, n, "api" if n < 50 else None) for n in range(100)]
        rows += [said(n, "orchestrator" if n % 2 else f"a{n % 40}", sid=f"s{n % 40}") for n in range(180)]
        rows += [said(600 + n, "orchestrator", check, "tick") for n in range(100)]
        self.assertEqual((ratios(rows)["old definition"], len(mission.owner_rows(rows))), (5.6, 180))
        self.assertEqual(ratios(rows + [said(n, None, sid="hand") for n in range(20)])["all messages"], 2.0)


class SpellTests(unittest.TestCase):
    def test_who_ended_a_blocked_spell(self) -> None:
        rows = [status(0, "blocked", "a"), said(10, "a"), status(0, "blocked: x", "b"), status(30, "in-progress", "b"),
                status(40, "blocked", "c"), said(50, "orchestrator")]
        self.assertEqual(mission.mission(rows)["blocked_spells"], {
            "ended by the owner": {"spells": 1, "minutes": 10.0}, "ended by the agent": {"spells": 1, "minutes": 30.0},
            "still open": {"spells": 1, "minutes": 10.0}})


class SilenceTests(unittest.TestCase):
    rows = [said(0), merged(10, 1), said(20), merged(60, 2), merged(100, 3), said(140), merged(150, 4), said(160)]

    def test_the_share_and_rate_of_merges_in_silent_hours(self) -> None:
        self.assertEqual(mission.mission(self.rows)["silent_hours"], {
            "share_of_merges": 0.5, "merges_per_silent_hour": 1.0, "merges_per_attended_hour": 3.0})

    def test_time_before_anything_was_logged_is_not_silence(self) -> None:
        rows = [said(0), merged(10, 1), said(20), {**merged(0, 2), "merged_at": at(-600)["ts"]}]
        found = mission.mission(rows, since=START - dt.timedelta(hours=100))
        self.assertEqual((found["merged_prs"], found["silent_hours"]["share_of_merges"]), (2, 0.0))

    def test_no_merge_gives_no_share(self) -> None:
        self.assertIsNone(mission.mission([said(0)])["silent_hours"]["share_of_merges"])

    def test_the_longest_stretch_without_a_command_while_an_agent_worked(self) -> None:
        rows = [status(0, "in-progress"), command(10), command(100, "orchestrator"), command(130), status(150, "pr-open"),
                command(900), status(1000, "done")]
        self.assertEqual(mission.mission(rows)["longest_no_command_minutes"], 90.0)

    def test_a_status_save_in_a_quiet_stretch_does_not_split_it(self) -> None:
        rows = [status(0, "in-progress", "a"), status(50, "in-progress", "b"), status(60, "pr-open", "b"), status(100, "done", "a")]
        self.assertEqual(mission.mission(rows)["longest_no_command_minutes"], 100.0)


class SummaryTests(unittest.TestCase):
    def test_reflect_run_does_not_count_a_merge_older_than_its_window(self) -> None:
        data = Path(tempfile.mkdtemp())
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        row = {"ts": now, "kind": "merge", "url": "u", "merged_at": "2020-01-01T00:00:00Z", "backfill": True}
        (data / "usage.jsonl").write_text(json.dumps(row) + "\n")
        with unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": str(data)}), unittest.mock.patch.object(sys, "argv", ["reflect.py"]), \
                unittest.mock.patch("builtins.print") as shown:
            reflect.main()
        self.assertEqual(json.loads(shown.call_args[0][0])["mission"]["merged_prs"], 0)

    def test_reflect_keeps_the_name_and_dates_merges_by_its_window(self) -> None:
        self.assertIs(reflect.mission, mission.mission)
        self.assertEqual(reflect.summary([merged(0, 1)], [], since=START + dt.timedelta(minutes=1))["mission"]["merged_prs"], 0)


if __name__ == "__main__":
    unittest.main()
