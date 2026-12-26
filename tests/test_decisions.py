"""Questions for the owner, and the words that say who acts next. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_0hermetic  # noqa: F401  (first: nothing here looks at the real processes and sessions)

# isort: split
import bus
import decisions
import fleet
import fleet_saved
import fleet_status
import fleet_status_waits
import fleet_waves
import mission
import notify
import state

AGENTS = ("api", "web")
REFRESH = decisions.refresh


class Fleet(unittest.TestCase):
    """A fleet of two agents, each with a repository folder; nothing reaches the real data folder or the claude CLI."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / ".sdlc").mkdir()
        spec = {"name": "e", "gates": {"merge": "ask"}, "agents": [{"name": n, "repo": "/nonexistent/o/app.git", "branch": n} for n in AGENTS]}
        (self.root / ".sdlc" / "fleet.json").write_text(json.dumps(spec))
        for name in (*AGENTS, bus.ORCHESTRATOR):
            (self.root / name / "app" / ".sdlc").mkdir(parents=True)
        self.patch(unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": str(self.root / "data"), "CLAUDECODE": "", "CLAUDE_CODE_SESSION_ID": ""}))
        for key in ("SDLC_FLEET_ROOT", "SDLC_AGENT_NAME", "SDLC_AGENT_WORKSPACE"):
            os.environ.pop(key, None)
        self.woke = unittest.mock.MagicMock()
        self.patch(unittest.mock.patch.object(notify, "wake_orchestrator", self.woke))
        self.patch(unittest.mock.patch.object(notify, "ring_orchestrator", return_value=None))
        self.woken = unittest.mock.MagicMock()
        self.patch(unittest.mock.patch.object(bus, "wake_recipient", self.woken))
        self.patch(unittest.mock.patch.object(decisions, "at_a_terminal", return_value=True))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def patch(self, patcher) -> None:
        patcher.start()
        self.addCleanup(patcher.stop)

    def become(self, name: str | None) -> None:
        """This process as the session of `name`, or a terminal outside the fleet."""
        for key in ("SDLC_FLEET_ROOT", "SDLC_AGENT_NAME", "SDLC_AGENT_WORKSPACE"):
            os.environ.pop(key, None)
        if name:
            os.environ.update(SDLC_FLEET_ROOT=str(self.root), SDLC_AGENT_NAME=name, SDLC_AGENT_WORKSPACE=str(self.root / name))
        os.chdir(self.root / name / "app" if name else self.root)

    def save(self, name: str, line: str) -> None:
        (self.root / name / "app" / ".sdlc" / "context.md").write_text(f"# Saved context\n**Status**: {line}\n**PR**: none\n")

    def definition(self) -> dict:
        return fleet.load_fleet(self.root)

    def status(self, name: str) -> dict:
        return fleet.read_status(self.root, self.definition()["agents"][AGENTS.index(name)])

    def messages(self) -> list[str]:
        return [m["text"] for m in bus.all_messages(self.root)]

    def run_state(self, *args: str) -> int:
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return state.main(["state.py", "status", *args])


class Waiting(Fleet):
    def test_waiting_names_who_acts_next_and_keeps_the_reason(self) -> None:
        for line, who, reason in (("waiting:owner - which store", "owner", "which store"), ("waiting:api.", "api", ""),
                                  ("Waiting:orchestrator (a file)", "orchestrator", "a file")):
            with self.subTest(line=line):
                said = fleet_saved.status_of(line)
                self.assertEqual((said.word, said.who, said.reason), ("waiting", who, reason))

    def test_waiting_that_names_nobody_stays_free_text(self) -> None:
        for line in ("waiting", "waiting for a reply", "waiting: on a reply"):
            with self.subTest(line=line):
                self.assertEqual(fleet_saved.status_of(line).word, "unknown")

    def test_a_waiting_agent_is_at_work_and_never_done(self) -> None:
        self.save("api", "waiting:web - its endpoint")
        found = self.status("api")
        self.assertEqual((found["status"], found["who"], found["reason"]), ("waiting", "web", "its endpoint"))
        self.assertEqual(fleet.waves(self.root)["running"][0]["who"], "web")
        self.assertNotIn("api", fleet.waves(self.root)["done"])

    def test_the_script_saves_waiting_only_with_a_known_name(self) -> None:
        self.become("api")
        self.save("api", "in-progress")
        for bad in ("waiting", "waiting:nobody", "waiting:api"):
            with self.subTest(value=bad):
                self.assertEqual(self.run_state(bad), 2)
        self.assertEqual(self.run_state("waiting:web", "--reason", "its **endpoint**\nplease"), 0)
        self.assertEqual(self.status("api")["reason"], "its endpoint please")
        self.assertEqual(self.run_state("blocked:push"), 0)

    def test_the_script_refuses_a_reason_it_would_lose(self) -> None:
        self.become("api")
        self.save("api", "in-progress")
        for args in (("blocked:push", "--reason", "x"), ("waiting:owner", "--reason"), ("waiting:owner", "--reason", "**"),
                     ("waiting:owner", "--reason", "--pr", "none"), ("waiting:owner", "--reason", "two", "words")):
            with self.subTest(args=args):
                self.assertEqual(self.run_state(*args), 2)
                self.assertEqual(self.status("api")["status"], "in-progress")

    def test_the_page_names_only_the_fleets_own_as_the_one_waited_for(self) -> None:
        self.save("api", "waiting:www.evil.example.com - x")
        page = fleet_status.Page(self.root, self.definition(), fleet_status.clock(), {})
        self.assertNotIn("evil", fleet_status.agent_lines(page)[0])

    def test_the_owner_sees_who_waits_on_them_and_nobody_else(self) -> None:
        self.save("api", "waiting:owner - pick a <store>, see https://example.com/x")
        self.save("web", "waiting:api - its endpoint")
        fleet_ = self.definition()
        look = fleet_status_waits.Look(self.root, fleet_, 0.0, True, [], {a["name"]: a for a in fleet_["agents"]}, [], [])
        self.assertEqual([i.text for i in fleet_status_waits.gate_items(look)], ["api: waits on you, no question asked: pick a store, see"])


class Readers(Fleet):
    def reasons(self, **entry) -> list[str]:
        with unittest.mock.patch.object(fleet_waves, "dependency_prs", return_value="PR 1"):
            return fleet_waves.wake_reasons(self.root, {"name": "api", "pr": None, "cannot_land_until": [], **entry})

    def test_landed_dependencies_wake_who_waits_for_an_agent_and_not_who_waits_for_the_owner(self) -> None:
        self.assertIn("merge dependencies landed", "".join(self.reasons(status="waiting", who="web")))
        self.assertEqual(self.reasons(status="waiting", who="owner"), [])

    def test_the_page_says_why_an_agent_waits(self) -> None:
        self.save("api", "waiting:web - its endpoint")
        page = fleet_status.Page(self.root, self.definition(), fleet_status.clock(), {})
        self.assertIn("saved waiting:web", fleet_status.agent_lines(page)[0])
        self.assertIn("reason: its endpoint", fleet_status.agent_lines(page)[0])
        self.assertNotIn("(waits on", fleet_status.agent_lines(page)[0])

    def test_waiting_on_the_owner_counts_as_a_blocked_spell(self) -> None:
        start = dt.datetime(2026, 1, 1).astimezone()
        rows = [{"kind": "status", "agent": "api", "status": value, "ts": (start + dt.timedelta(minutes=at)).isoformat()}
                for value, at in (("waiting:owner", 0), ("in-progress", 5), ("waiting:web", 10), ("in-progress", 20))]
        spells = mission.blocked_spells(rows, [], start + dt.timedelta(minutes=30))
        self.assertEqual(spells["ended by the agent"], {"spells": 1, "minutes": 5.0})


class Repeats(Fleet):
    def test_the_same_word_and_reason_is_reported_once(self) -> None:
        self.become("api")
        for text in ("status waiting:owner - a; pr none", "status waiting:owner - a; pr none", "status waiting:owner - b; pr none",
                     "status in-progress; pr none", "status waiting:owner - b; pr none"):
            notify.notify(text)
        self.assertEqual([t.split(";")[0] for t in self.messages()],
                         ["status waiting:owner - a", "status waiting:owner - b", "status in-progress", "status waiting:owner - b"])
        self.assertEqual(self.woke.call_count, 4)

    def test_the_script_and_the_saved_file_report_one_status_once(self) -> None:
        self.become("api")
        self.save("api", "in-progress")
        self.run_state("waiting:owner", "--reason", "Need the key.")
        fields = notify.fields_of((self.root / "api" / "app" / ".sdlc" / "context.md").read_text())
        notify.notify(f"status {fields['Status']}; pr {fields['PR']}")
        self.assertEqual(len(self.messages()), 1)

    def test_a_new_session_reports_again(self) -> None:
        self.become("api")
        for session in ("one", "two"):
            with unittest.mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": session}):
                notify.notify("status in-progress; pr none")
        self.assertEqual(len(self.messages()), 2)

    def test_a_sender_that_knows_no_session_repeats_nothing(self) -> None:
        self.become("api")
        for session in ("one", ""):
            with unittest.mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": session}):
                notify.notify("status in-progress; pr none")
        self.assertEqual(len(self.messages()), 1)

    def test_a_new_commit_in_the_clone_is_news(self) -> None:
        self.become("api")
        repo = self.root / "api" / "app"
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "init", "-q"], cwd=repo, check=True)
        for message in ("first", "rework"):
            subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", message], cwd=repo, check=True)
            for _ in range(2):
                notify.notify("status pr-open; pr https://github.com/o/r/pull/1")
        self.assertEqual(len(self.messages()), 2)

    def test_other_messages_are_never_dropped(self) -> None:
        self.become("api")
        notify.notify("api is stopped")
        notify.notify("api is stopped")
        self.assertEqual(len(self.messages()), 2)


QUESTION = ["Keep the old column?", "--a", "keep it", "--b", "drop it", "--recommend", "a", "--meanwhile", "I build slice 2",
            "--unanswered", "the column stays"]


class Questions(Fleet):
    def setUp(self) -> None:
        super().setUp()
        self.patch(unittest.mock.patch.object(decisions, "refresh"))  # the page asks the claude CLI for sessions

    def verb(self, *args: str) -> tuple[int, str]:
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = fleet.main(list(args))
        return code, out.getvalue()

    def asked(self, by: str, *, times: int = 1) -> None:
        self.become(by)
        for _ in range(times):
            self.assertEqual(self.verb("ask", *QUESTION)[0], 0)

    def record(self) -> dict:
        return json.loads(decisions.record_file(self.root).read_text())

    def look(self) -> fleet_status_waits.Look:
        fleet_ = self.definition()
        return fleet_status_waits.Look(self.root, fleet_, 0.0, True, [], {a["name"]: a for a in fleet_["agents"]}, [], [])

    def page(self) -> str:
        with unittest.mock.patch.object(fleet_status_waits, "listing_or_none", return_value=[]):
            return "\n".join(fleet_status_waits.waiting(self.root, self.definition(), 0.0, {})[0])


class Ask(Questions):
    def test_a_question_is_numbered_recorded_and_told_to_the_orchestrator(self) -> None:
        self.asked("api")
        self.asked("orchestrator")
        self.assertEqual([(q["n"], q["by"], q["recommended"], q["answer"]) for q in self.record()["questions"]],
                         [(1, "api", "a", None), (2, "orchestrator", "a", None)])
        self.assertEqual(sum("question 1 for the owner" in m for m in self.messages()), 1)

    def test_a_question_that_is_not_complete_is_refused(self) -> None:
        self.become("api")
        only_one = ["Q?", "--a", "x", "--recommend", "a", "--meanwhile", "m", "--unanswered", "u"]
        unknown_pick = [*QUESTION[:5], "--recommend", "c", *QUESTION[7:]]
        no_fallback = QUESTION[:-2]
        for args in (only_one, unknown_pick, no_fallback, ["x" * 201, *QUESTION[1:]]):
            with self.subTest(args=args[:3]):
                self.assertNotEqual(self.verb("ask", *args)[0], 0)
        self.assertFalse(decisions.record_file(self.root).exists())

    def test_two_programs_at_once_get_two_numbers(self) -> None:
        threads = [threading.Thread(target=decisions.add, args=(self.root, "api", "Q?", {"a": "x", "b": "y"}, "a", "m", "u")) for _ in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(q["n"] for q in self.record()["questions"]), list(range(1, 21)))

    def test_a_damaged_record_is_reported_and_kept(self) -> None:
        self.asked("api")
        decisions.record_file(self.root).write_text("{broken")
        code, said = self.verb("ask", *QUESTION)
        self.assertEqual((code, "kept as it is" in said), (2, True))
        self.assertEqual(decisions.record_file(self.root).read_text(), "{broken")
        self.assertIn("could not be read", self.page())


class Answer(Questions):
    def test_the_owner_answers_several_in_one_line_and_the_askers_are_told(self) -> None:
        self.asked("api")
        self.asked("web")
        self.become(None)
        code, _ = self.verb("answer", "1 a, 2 B")
        self.assertEqual(code, 0)
        self.assertEqual([(q["answer"]["letter"], q["answer"]["by"]) for q in self.record()["questions"]], [("a", "terminal"), ("b", "terminal")])
        told = [(m["to"], m["text"]) for m in bus.all_messages(self.root) if m["text"].startswith("answer to")]
        self.assertEqual([to for to, _ in told], ["api", "web"])
        self.assertIn("b) drop it", told[1][1])
        self.assertIn("opens no gate", told[1][1])
        self.assertNotIn("#1", self.page().split("answered")[0])

    def test_one_wrong_part_changes_nothing(self) -> None:
        self.asked("api", times=2)
        self.become(None)
        self.assertEqual(self.verb("answer", "1 a")[0], 0)
        for line in ("2 a, 9 a", "2 c", "1 b, 2 a", "2 a, 2 b", "2 a and more", ""):
            with self.subTest(line=line):
                self.assertEqual(self.verb("answer", line)[0], 2)
                self.assertIsNone(self.record()["questions"][1]["answer"])

    def test_an_agent_answers_no_question(self) -> None:
        self.asked("api")
        for who in ("api", "web"):
            self.become(who)
            self.assertEqual(self.verb("answer", "1 a", "--said", "1 a")[0], 2)
        with unittest.mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": str(self.root)}):
            os.chdir(self.root / "api" / "app")
            for key in ("SDLC_AGENT_NAME", "SDLC_AGENT_WORKSPACE"):
                os.environ.pop(key, None)
            self.assertEqual(self.verb("answer", "1 a", "--said", "1 a")[0], 2)
        self.assertIsNone(self.record()["questions"][0]["answer"])

    def test_the_orchestrator_passes_on_the_owners_words_and_the_page_shows_how(self) -> None:
        self.asked("orchestrator")
        self.become("orchestrator")
        self.assertEqual(self.verb("answer", "1 b")[0], 2)
        self.assertEqual(self.verb("answer", "1 b", "--said", "1 b please")[0], 0)
        self.assertEqual(self.record()["questions"][0]["answer"]["said"], "1 b please")
        self.assertIn('answered #1 b) drop it · passed on by the orchestrator, typed: "1 b please"', self.page())

    def test_old_answers_leave_the_record_and_their_numbers_stay_used(self) -> None:
        self.asked("api")
        self.become(None)
        self.verb("answer", "1 a")
        with unittest.mock.patch.object(decisions, "now", return_value=decisions.now() + dt.timedelta(days=31)):
            self.asked("api")
        self.assertEqual([q["n"] for q in self.record()["questions"]], [2])


class Hardening(Questions):
    def test_without_a_keyboard_or_in_any_session_an_answer_needs_the_owners_words(self) -> None:
        self.asked("api")
        self.become(None)
        with unittest.mock.patch.object(decisions, "at_a_terminal", return_value=False):
            self.assertEqual(self.verb("answer", "1 a")[0], 2)
        with unittest.mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            self.assertEqual(self.verb("answer", "1 a")[0], 2)
        self.assertIsNone(self.record()["questions"][0]["answer"])

    def test_an_agent_known_only_by_its_session_answers_nothing(self) -> None:
        self.asked("api")
        self.become(None)
        (self.root / bus.ORCHESTRATOR / "sessions.json").write_text(json.dumps({"api": "sid-api"}))
        with unittest.mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "sid-api"}):
            self.assertEqual(self.verb("answer", "1 a", "--said", "1 a")[0], 2)

    def test_an_answer_wakes_the_asker_and_a_question_wakes_nobody(self) -> None:
        self.asked("api")
        self.woken.assert_not_called()
        self.become(None)
        self.verb("answer", "1 a")
        self.woken.assert_called_once_with("api")

    def test_the_orchestrators_question_answered_outside_the_fleet_reaches_it(self) -> None:
        self.asked("orchestrator")
        self.become(None)
        with unittest.mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            self.assertEqual(self.verb("answer", "1 a", "--said", "1 a")[0], 0)
        self.assertEqual([m["text"][:25] for m in bus.pending(self.root, bus.ORCHESTRATOR)], ["answer to your question 1"])

    def test_an_answer_that_could_not_be_told_is_told_later(self) -> None:
        self.asked("api")
        self.become(None)
        with unittest.mock.patch.object(bus, "send", side_effect=OSError("disk")):
            self.assertEqual(self.verb("answer", "1 a")[0], 0)
        self.assertFalse(self.record()["questions"][0]["answer"]["told"])
        self.asked("web")
        self.assertTrue(self.record()["questions"][0]["answer"]["told"])
        self.assertEqual(sum(m.startswith("answer to") for m in self.messages()), 1)

    def test_an_answer_that_was_sent_is_not_sent_again_when_the_wake_fails(self) -> None:
        self.asked("api")
        self.become(None)
        self.woken.side_effect = OSError("no process")
        self.assertEqual(self.verb("answer", "1 a")[0], 0)
        self.woken.side_effect = None
        self.asked("web")
        self.assertEqual(sum(m.startswith("answer to") for m in self.messages()), 1)

    def test_a_record_with_half_an_answer_is_damaged_and_nothing_is_said_done(self) -> None:
        self.asked("api", times=2)
        record = self.record()
        record["questions"][0]["answer"] = {"at": decisions.now().isoformat()}
        decisions.record_file(self.root).write_text(json.dumps(record))
        self.become(None)
        code, said = self.verb("answer", "2 a, 1 a")
        self.assertEqual((code, "nothing changed" in said), (2, True))
        self.assertEqual(self.messages().count("answer"), 0)

    def test_a_number_stays_used_after_the_record_is_moved_away(self) -> None:
        self.asked("api")
        decisions.record_file(self.root).unlink()
        self.asked("api")
        self.assertEqual([q["n"] for q in self.record()["questions"]], [2])

    def test_one_asker_cannot_fill_the_page(self) -> None:
        self.asked("api", times=decisions.MOST_OPEN)
        self.assertEqual(self.verb("ask", *QUESTION)[0], 2)

    def test_links_and_escapes_do_not_reach_the_owner_and_long_text_is_cheap(self) -> None:
        self.assertEqual(decisions.clean("see evil.example/login now\x1b]8", 80), "see now 8")
        started = time.monotonic()
        decisions.clean("a" * 200_000, 100)
        self.assertLess(time.monotonic() - started, 1)

    def test_a_page_that_cannot_be_written_does_not_lose_the_question(self) -> None:
        self.become("api")
        with unittest.mock.patch.object(decisions, "refresh", REFRESH), unittest.mock.patch.object(fleet_status, "write", side_effect=OSError):
            code, said = self.verb("ask", *QUESTION)
        self.assertEqual((code, "was not updated" in said, len(self.record()["questions"])), (0, True, 1))


class Page(Questions):
    def test_open_questions_show_oldest_first_with_what_a_reply_cannot_do(self) -> None:
        self.asked("api")
        self.asked("web")
        text = self.page()
        self.assertLess(text.index("#1 api asks: Keep the old column?"), text.index("#2 web asks"))
        for part in ("a) keep it (recommended)", "b) drop it", "meanwhile: I build slice 2", "if nobody answers: the column stays",
                     "opens no gate, grants no trust"):
            self.assertIn(part, text)

    def test_waiting_on_the_owner_without_a_question_says_so(self) -> None:
        self.save("web", "waiting:owner - the key")
        self.assertIn("web: waits on you, no question asked: the key", self.page())
        self.asked("web")
        self.assertNotIn("web: waits on you", self.page())


REPO = Path(__file__).resolve().parent.parent


class Texts(Fleet):
    def skill(self, name: str) -> str:
        return (REPO / "skills" / name / "SKILL.md").read_text()

    def test_a_fleet_session_gets_the_list_where_a_skill_would_ask_a_person(self) -> None:
        for name in ("debug", "rebase", "plan", "pr", "wrap", "orchestrate"):
            with self.subTest(skill=name):
                self.assertIn('fleet.py" ask', self.skill(name))
        self.assertIn("skip the two questions", self.skill("why"))
        self.assertIn("instead of stopping", self.skill("load"))
        self.assertIn("waiting:<who>", self.skill("save"))
        for name, order in (("debug", "save **Status**: blocked"), ("rebase", "save **Status**: blocked"), ("orchestrate", "say so and stop")):
            self.assertNotIn(order, self.skill(name))

    def test_the_start_texts_tell_nobody_to_wait_for_a_person(self) -> None:
        fleet_: dict = {**self.definition(), "gates": {"push": "ask"}}
        agent = fleet.launch_command(self.root, fleet_["agents"][0], fleet_)
        boss = fleet.orchestrator_command(self.root, fleet_)
        self.assertIn("fleet.py ask", agent)
        self.assertIn("waiting:<who>", agent)
        self.assertIn("never assume what cannot be undone", agent)
        for order in ("wait for that approval", "decision only the human"):
            self.assertNotIn(order, agent)
        self.assertNotIn("blocked on a human", boss)
        self.assertIn("fleet.py ask", boss)


class Compact(Fleet):
    def told(self, name: str) -> str:
        env = {**os.environ, "SDLC_FLEET_ROOT": str(self.root), "SDLC_AGENT_NAME": name, "SDLC_AGENT_WORKSPACE": str(self.root / name),
               "SDLC_GATES": "push=auto,merge=ask"}
        folder = self.root / name / "app"
        return subprocess.run([sys.executable, str(REPO / "scripts" / "precompact.py")], input=json.dumps({"cwd": str(folder)}),
                              cwd=folder, env=env, capture_output=True, text=True, check=True).stdout

    def test_the_brief_gates_questions_and_next_step_are_said_again(self) -> None:
        subprocess.run(["git", "init", "-q"], cwd=self.root / "api" / "app", check=True)
        (self.root / "api" / "BRIEF.md").write_text("do it\n")
        (self.root / "api" / "app" / ".sdlc" / "context.md").write_text("**Status**: in-progress\n**Next**: /sdlc:red slice 2\n")
        decisions.add(self.root, "api", "Keep the old column?", {"a": "keep", "b": "drop"}, "a", "slice 2", "it stays")
        decisions.add(self.root, "web", "Not yours?", {"a": "x", "b": "y"}, "a", "m", "u")
        said = self.told("api")
        for part in (str(self.root / "api" / "BRIEF.md"), "push=ask", "merge=ask", "#1 Keep the old column?", "/sdlc:red slice 2", "fleet.py"):
            self.assertIn(part, said)
        self.assertNotIn("Not yours", said)

    def test_the_next_step_is_said_as_it_was_saved(self) -> None:
        subprocess.run(["git", "init", "-q"], cwd=self.root / "api" / "app", check=True)
        step = "merge https://github.com/o/r/pull/12 then run pytest tests/a.py[x]"
        (self.root / "api" / "app" / ".sdlc" / "context.md").write_text(f"**Next**: {step}\n")
        self.assertIn(f"next step: {step}", self.told("api"))

    def test_a_damaged_record_does_not_stop_the_compaction(self) -> None:
        decisions.record_file(self.root).write_text("{broken")
        self.assertIn("could not be read", self.told("api"))


if __name__ == "__main__":
    unittest.main()
