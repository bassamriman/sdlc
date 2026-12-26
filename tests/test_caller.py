"""Who is calling is answered from the process tree and the session list, never from what a command can rewrite. Python 3.9+."""
from __future__ import annotations

import contextlib
import io
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_0hermetic import SCRIPTS  # first: it puts scripts/ on the path

# isort: split
import bus
import caller
import fleet

SHELL = caller.Process(400, 300, "/bin/zsh -c python3 fleet.py")
SESSION = caller.Process(300, 200, "claude bg-spare --bg-spare /tmp/x.sock")
DAEMON = caller.Process(200, 1, "/opt/bin/claude daemon run")
TERMINAL = caller.Process(100, 1, "-zsh")
IN_SESSION = [SHELL, SESSION, DAEMON]
IN_TERMINAL = [SHELL, TERMINAL]
RUN_VERBS = ("relaunch", "reset", "rename", "wake", "orchestrate", "up", "prune", "retire", "migrate", "launch", "fanout", "cleanup", "deps", "trust")


def make_root() -> Path:
    root = Path(tempfile.mkdtemp()).resolve()
    (root / ".sdlc").mkdir()
    agents = [{"name": n, "repo": f"git@github.com:o/{n}.git", "branch": n, "brief": "b"} for n in ("api", "web")]
    standing = [{"name": "scout", "repo": "r", "brief": "b"}]
    (root / ".sdlc" / "fleet.json").write_text(json.dumps({"name": "e", "base": "main", "agents": agents, "standing": standing}))
    return root


def row(root: Path, folder: str, name: str, pid: int = 300) -> dict:
    return {"pid": pid, "cwd": str(root / folder), "name": name, "sessionId": f"id-{name}"}


def seen(chain, rows=(), terminal: bool = True):
    return lambda: caller.Look(chain, terminal, lambda: None if rows is None else list(rows), tuple(n for n in caller.MARKERS if os.environ.get(n)))


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.root = make_root()
        for patcher in (mock.patch.dict(os.environ, {name: "" for name in caller.MARKERS}), mock.patch.object(caller, "RELIST_SECONDS", 0)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def who(self, chain, rows=(), terminal=True, **env) -> caller.Caller:
        with mock.patch.object(caller, "look", seen(chain, rows, terminal)), mock.patch.dict(os.environ, env):
            return caller.who(self.root)


class Evidence(Case):
    def test_a_terminal_with_no_session_above_is_the_owner(self) -> None:
        self.assertEqual(self.who(IN_TERMINAL).kind, "owner")

    def test_no_terminal_is_not_the_owner(self) -> None:
        self.assertEqual(self.who(IN_TERMINAL, terminal=False).kind, "unattended")

    def test_a_process_a_session_left_behind_is_unknown(self) -> None:
        for name in caller.MARKERS:
            with self.subTest(name):
                self.assertEqual(self.who(IN_TERMINAL, terminal=False, **{name: "api"}).kind, "unknown")
                self.assertEqual(self.who(IN_TERMINAL, **{name: "api"}).kind, "unknown")

    def test_an_agent_is_its_folder_and_its_name(self) -> None:
        found = self.who(IN_SESSION, [row(self.root, "api/api", "sdlc/e/api")])
        self.assertEqual((found.kind, found.name), ("agent", "api"))

    def test_the_variables_lose_and_the_line_says_so(self) -> None:
        found = self.who(IN_SESSION, [row(self.root, "api/api", "sdlc/e/api")], SDLC_AGENT_NAME="orchestrator")
        self.assertEqual((found.kind, found.name), ("agent", "api"))
        self.assertIn("SDLC_AGENT_NAME says orchestrator", found.line())

    def test_the_orchestrator_and_a_standing_agent(self) -> None:
        for folder, name, kind in (("orchestrator", "orchestrator", "orchestrator"), (".sdlc/standing/scout", "scout", "standing")):
            with self.subTest(name):
                self.assertEqual(self.who(IN_SESSION, [row(self.root, folder, f"sdlc/e/{name}")]).kind, kind)

    def test_a_folder_and_a_name_that_disagree_are_unknown_and_both_are_named(self) -> None:
        found = self.who(IN_SESSION, [row(self.root, "api/api", "sdlc/e/orchestrator")])
        self.assertEqual(found.kind, "unknown")
        self.assertIn("sdlc/e/orchestrator", found.evidence)
        self.assertIn("sdlc/e/api", found.evidence)

    def test_two_live_sessions_for_one_agent_are_unknown(self) -> None:
        rows = [row(self.root, "api/api", "sdlc/e/api"), row(self.root, "api/api", "copy", pid=999)]
        found = self.who(IN_SESSION, rows)
        self.assertEqual(found.kind, "unknown")
        self.assertIn("copy", found.evidence)

    def test_the_outermost_session_answers_for_one_started_inside_it(self) -> None:
        chain = [caller.Process(400, 350, SHELL.command), caller.Process(350, 300, "claude -p hi"), SESSION, DAEMON]
        rows = [row(self.root, "orchestrator", "sdlc/e/orchestrator", pid=350), row(self.root, "api/api", "sdlc/e/api")]
        self.assertEqual(self.who(chain, rows).name, "api")

    def test_a_session_elsewhere_is_outside_and_one_in_the_fleet_folder_is_not(self) -> None:
        self.assertEqual(self.who(IN_SESSION, [{"pid": 300, "cwd": "/elsewhere", "name": "mine"}]).kind, "outside")
        self.assertEqual(self.who(IN_SESSION, [row(self.root, "resources", "mine")]).kind, "unknown")

    def test_a_session_of_another_fleet_is_foreign(self) -> None:
        self.assertEqual(self.who(IN_SESSION, [{"pid": 300, "cwd": "/elsewhere", "name": "sdlc/other/orchestrator"}]).kind, "foreign")

    def test_an_unlisted_session_or_no_answer_is_unknown(self) -> None:
        for rows in ([], None):
            with self.subTest(rows=rows):
                self.assertEqual(self.who(IN_SESSION, rows).kind, "unknown")
        self.assertEqual(self.who(None).kind, "unknown")

    def test_a_session_missing_from_the_first_listing_is_listed_once_more(self) -> None:
        answers = [[], [row(self.root, "api/api", "sdlc/e/api")]]
        with mock.patch.object(caller, "look", lambda: caller.Look(IN_SESSION, True, lambda: answers.pop(0))):
            self.assertEqual(caller.who(self.root).kind, "agent")


class Verbs(Case):
    def allowed(self, folder: str, name: str, *argv: str, rows=None) -> bool:
        rows = [row(self.root, folder, name)] if rows is None else rows
        with mock.patch.object(caller, "look", seen(IN_SESSION, rows)):
            return caller.refusal(self.root, argv[0], list(argv[1:])) is None

    def every_change(self):
        for verb in RUN_VERBS:
            yield [verb, "web", "--run"]
        yield from (["init", "f.json"], ["sync"], ["resume", "web"], ["pause", "web"], ["standing", "once"], ["standing", "run"])

    def test_an_agent_changes_nothing_but_its_own_retirement(self) -> None:
        for argv in self.every_change():
            with self.subTest(argv=argv):
                self.assertFalse(self.allowed("api/api", "sdlc/e/api", *argv))
        self.assertTrue(self.allowed("api/api", "sdlc/e/api", "retire", "api", "--run"))
        for extra in ("--force", "--delete-clone"):
            self.assertFalse(self.allowed("api/api", "sdlc/e/api", "retire", "api", extra, "--run"))

    def test_the_orchestrator_does_all_but_trust(self) -> None:
        for argv in self.every_change():
            with self.subTest(argv=argv):
                self.assertEqual(self.allowed("orchestrator", "sdlc/e/orchestrator", *argv), argv[0] != "trust")

    def test_reads_and_deliveries_ask_nobody(self) -> None:
        def unasked():
            raise AssertionError("a read listed processes")

        with mock.patch.object(caller, "look", unasked):
            for argv in (["status"], ["waves"], ["agents"], ["du"], ["trust", "--check"], ["trust"], ["retire", "web"], ["wake", "web"],
                         ["orchestrate", "--wait", "1"], ["standing", "status"], ["land", "u"], ["wake", "web", "--once", "--run"],
                         ["fanout-wake", "--run"], ["watch"], ["view", "--run"]):
                with self.subTest(argv=argv):
                    self.assertIsNone(caller.refusal(self.root, argv[0], argv[1:]))

    def test_a_forced_delivery_is_no_delivery(self) -> None:
        self.assertFalse(self.allowed("api/api", "sdlc/e/api", "wake", "web", "--once", "--force-restart", "--run"))

    def test_an_outside_session_starts_a_fleet_but_not_over_a_live_orchestrator(self) -> None:
        mine = {"pid": 300, "cwd": "/elsewhere", "name": "mine"}
        live = row(self.root, "orchestrator", "sdlc/e/orchestrator", pid=999)
        for verb in (["up", "--run"], ["init", "f.json"]):
            self.assertTrue(self.allowed("", "", *verb, rows=[mine]))
            self.assertFalse(self.allowed("", "", *verb, rows=[mine, live]))
        self.assertFalse(self.allowed("", "", "sync", rows=[mine]))

    def test_a_scheduled_job_may_only_poll(self) -> None:
        with mock.patch.object(caller, "look", seen(IN_TERMINAL, (), False)):
            for verb in ("run", "once"):
                self.assertIsNone(caller.refusal(self.root, "standing", [verb]))
            self.assertIn("terminal window", caller.refusal(self.root, "sync", []) or "")

    def test_a_scheduled_job_polls_nothing_where_no_standing_agent_is_listed(self) -> None:
        (self.root / ".sdlc" / "fleet.json").write_text(json.dumps({"name": "e", "agents": []}))
        with mock.patch.object(caller, "look", seen(IN_TERMINAL, (), False)):
            self.assertIsNotNone(caller.refusal(self.root, "standing", ["run"]))

    def test_main_refuses_before_anything_runs(self) -> None:
        out = io.StringIO()
        with mock.patch.object(caller, "look", seen(IN_SESSION, [row(self.root, "api/api", "sdlc/e/api")])), \
                mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": str(self.root)}), mock.patch.object(fleet, "dispatch") as ran, \
                contextlib.redirect_stderr(out):
            self.assertEqual(fleet.main(["pause", "web"]), 2)
        ran.assert_not_called()
        self.assertIn("agent api", out.getvalue())


class Starting(Case):
    """A session that sits in the folder of a fleet that is not there yet starts it."""

    def start(self, root: Path, argv: list) -> int:
        mine = [{"pid": 300, "cwd": str(root), "name": "mine"}]
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(root)
        with mock.patch.object(caller, "look", seen(IN_SESSION, mine)), mock.patch.object(fleet, "dispatch", return_value=0) as ran, \
                mock.patch.object(fleet, "init", return_value={}) as made, mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": ""}), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = fleet.main(argv)
        self.assertEqual(ran.called or made.called, code == 0)
        return code

    def test_up_from_the_new_fleets_own_folder(self) -> None:
        root = Path(tempfile.mkdtemp()).resolve()
        self.assertEqual(self.start(root, ["up", "--run"]), 0)

    def test_init_from_the_new_fleets_own_folder(self) -> None:
        root = Path(tempfile.mkdtemp()).resolve()
        (root / "f.json").write_text("{}")
        self.assertEqual(self.start(root, ["init", str(root / "f.json")]), 0)

    def test_init_over_a_fleet_is_still_refused_from_its_folder(self) -> None:
        (self.root / "f.json").write_text("{}")
        self.assertEqual(self.start(self.root, ["init", str(self.root / "f.json")]), 2)


class Listing(unittest.TestCase):
    """The program asked for the sessions, and what it is given."""

    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp()).resolve()

    def stub(self, body: str, name: str = "claude") -> str:
        path = self.folder / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)
        return str(path)

    def test_the_outermost_claude_above_is_asked_and_not_the_paths(self) -> None:
        outer, inner = self.stub("", "claude"), "/nonexistent/claude"
        chain = [caller.Process(3, 2, f"{inner} -p x"), caller.Process(2, 1, f"{outer} daemon run")]
        with mock.patch.object(shutil, "which", return_value="/from/path/claude"):
            self.assertEqual(caller.claude_program(chain), outer)

    def test_a_usual_place_is_tried_before_the_path(self) -> None:
        with mock.patch.object(caller, "USUAL", (self.stub(""),)), mock.patch.object(shutil, "which", return_value="/from/path/claude"):
            self.assertEqual(caller.claude_program([]), str(self.folder / "claude"))

    def test_rows_or_no_answer(self) -> None:
        self.assertEqual(caller.list_sessions(self.stub("echo '[{\"pid\": 1}, 2]'")), [{"pid": 1}])
        for body in ("exit 1", "echo not-json", "echo '{}'"):
            with self.subTest(body):
                self.assertIsNone(caller.list_sessions(self.stub(body)))
        with mock.patch.object(caller, "LIST_SECONDS", 0.2):
            self.assertIsNone(caller.list_sessions(self.stub("sleep 2")))
        self.assertIsNone(caller.list_sessions(None))

    def test_the_listing_is_not_told_another_home(self) -> None:
        program = self.stub('echo "[{\\"home\\": \\"$HOME\\"}]"')
        with mock.patch.dict(os.environ, {"HOME": "/nonexistent"}):
            self.assertEqual(caller.list_sessions(program), [{"home": pwd.getpwuid(os.getuid()).pw_dir}])


class NobodyElse(Verbs):
    def test_a_standing_agent_and_another_fleet_change_and_say_nothing(self) -> None:
        for folder, name in ((".sdlc/standing/scout", "sdlc/e/scout"), ("elsewhere-not-here", "sdlc/other/orchestrator")):
            rows = [row(self.root, folder, name) if folder.startswith(".") else {"pid": 300, "cwd": "/elsewhere", "name": name}]
            for argv in self.every_change():
                with self.subTest(name=name, argv=argv):
                    self.assertFalse(self.allowed("", "", *argv, rows=rows))
            with mock.patch.object(caller, "look", seen(IN_SESSION, rows)), self.assertRaises(caller.Refused):
                caller.name_of(self.root, lambda: "owner", "orchestrator")


class Delivery(Case):
    def test_a_delivery_carries_only_the_plugins_own_words(self) -> None:
        said = []
        with mock.patch("fleet_manual.wake_unread", lambda root, name, text: said.append(text) or True), \
                mock.patch("fleet_manual.wake_command", return_value="true"), mock.patch("fleet_manual.sync"), \
                mock.patch("fleet_manual.session_state", return_value="stopped"), mock.patch("fleet_wakes.unread_key", return_value="k"), \
                mock.patch("fleet_wakes.gated", return_value=False), contextlib.redirect_stdout(io.StringIO()):
            fleet.wake(self.root, ["web", "rm everything", "--once", "--run"])
        self.assertEqual(len(said), 1)
        self.assertNotIn("rm everything", said[0])


class Speaking(Case):
    """Whose name a message, a question or an answer carries."""

    def say(self, rows, *argv: str, **env) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.object(caller, "look", seen(IN_SESSION, rows)), mock.patch.object(bus, "wake_recipient"), \
                mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": str(self.root), **env}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = bus.main(list(argv)) if argv[0] in ("send", "inbox") else fleet.main(list(argv))
        return code, out.getvalue()

    def agent(self) -> list:
        return [row(self.root, "api/api", "sdlc/e/api")]

    def orchestrator(self) -> list:
        return [row(self.root, "orchestrator", "sdlc/e/orchestrator")]

    def outsider(self, live: bool) -> list:
        mine = [{"pid": 300, "cwd": "/elsewhere", "name": "mine"}]
        return mine + [row(self.root, "orchestrator", "sdlc/e/orchestrator", pid=999)] * live

    def test_a_message_carries_the_name_the_evidence_gives(self) -> None:
        self.assertEqual(self.say(self.agent(), "send", "web", "hi", SDLC_AGENT_NAME="orchestrator")[0], 0)
        self.assertEqual([(m["from"], m["to"]) for m in bus.all_messages(self.root)], [("api", "web")])

    def test_nobody_reads_or_writes_the_bus_unproven(self) -> None:
        for rows in ([], self.outsider(live=True)):
            for argv in (["send", "web", "hi"], ["inbox"]):
                with self.subTest(argv=argv, rows=rows):
                    self.assertEqual(self.say(rows, *argv)[0], 2)
        self.assertEqual(self.say(self.outsider(live=False), "send", "web", "hi")[0], 0)

    def test_a_message_is_not_lost_when_the_listing_gives_no_answer(self) -> None:
        mine = {"SDLC_AGENT_NAME": "api", "SDLC_AGENT_WORKSPACE": str(self.root / "api")}
        (self.root / "api" / "api").mkdir(parents=True, exist_ok=True)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root / "api" / "api")
        self.assertEqual(self.say(None, "send", "web", "hi", **mine)[0], 0)
        self.assertEqual([(m["from"], "unproven" in m) for m in bus.all_messages(self.root)], [("api", True)])
        (self.root / "web").mkdir(exist_ok=True)
        os.chdir(self.root / "web")
        code, shown = self.say(None, "inbox", SDLC_AGENT_NAME="web", SDLC_AGENT_WORKSPACE=str(self.root / "web"))
        self.assertEqual(code, 0)
        self.assertIn("api (unproven) -> web", shown)
        os.chdir(self.root / "api" / "api")
        for env in ({**mine, "SDLC_AGENT_NAME": "web"}, {"SDLC_AGENT_NAME": "api"}, {}):
            with self.subTest(env=env):
                self.assertEqual(self.say(None, "send", "web", "hi", **env)[0], 2)
        asked = ["ask", "which?", "--a", "one", "--b", "two", "--recommend", "a", "--meanwhile", "a", "--unanswered", "a"]
        self.assertEqual(self.say(None, *asked, **mine)[0], 2)  # only words go unproven
        self.assertEqual(self.say(None, "answer", "1 a", "--said", "1 a", **mine)[0], 2)

    def test_a_message_waits_five_seconds_for_the_listing_and_no_longer(self) -> None:
        waited = []
        look = lambda: caller.Look(IN_SESSION, True, lambda: waited.append(caller.LIST_SECONDS))
        with mock.patch.object(caller, "look", look), mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": str(self.root)}), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(bus.main(["send", "web", "hi"]), 2)
        self.assertEqual((waited, caller.LIST_SECONDS), ([5], 20))

    def test_an_agent_answers_no_question_whatever_it_carries(self) -> None:
        asked = ["ask", "which store?", "--a", "one", "--b", "two", "--recommend", "a", "--meanwhile", "a", "--unanswered", "a"]
        self.assertEqual(self.say(self.agent(), *asked)[0], 0)
        self.assertEqual(self.say(self.agent(), "answer", "1 a", "--said", "1 a", SDLC_AGENT_NAME="orchestrator")[0], 2)
        for rows in ([], self.outsider(live=True)):
            self.assertEqual(self.say(rows, "answer", "1 a", "--said", "1 a")[0], 2)
        self.assertEqual(self.say(self.orchestrator(), "answer", "1 a")[0], 2)  # without the owner's words
        self.assertEqual(self.say(self.orchestrator(), "answer", "1 a", "--said", "1 a")[0], 0)


class NoSwitch(unittest.TestCase):
    """The real fleet.py, with every variable the tests use. It is left behind first, so it lists no session."""

    def refused(self, **variables) -> str:
        root = make_root()
        env = {**os.environ, "SDLC_FLEET_ROOT": str(root), "SDLC_EPIC": "e", "SDLC_DATA_DIR": str(root / "data"),
               "SDLC_JOBS_DIR": str(root / "jobs"), "SDLC_GATES": "launch=auto", "SDLC_GATE": "off", **variables}
        script = '(sleep 1; "$@" >"$OUT" 2>&1; echo $? >"$OUT.code") </dev/null >/dev/null 2>&1 &'
        out, code = root / "out", root / "out.code"
        subprocess.run(["sh", "-c", script, "sh", sys.executable, str(SCRIPTS / "fleet.py"), "sync"], env={**env, "OUT": str(out)},
                       start_new_session=True, check=True)
        deadline = time.monotonic() + 60
        while not (code.exists() and code.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(code.read_text().strip(), "2", out.read_text())
        self.assertFalse((root / "orchestrator").exists())
        return out.read_text()

    def test_no_variable_names_a_caller_or_switches_the_check_off(self) -> None:
        named = {"SDLC_AGENT_NAME": "orchestrator", "SDLC_AGENT_WORKSPACE": "/x/orchestrator", "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "x"}
        self.assertIn("left behind", self.refused(**named))
        self.assertIn("no terminal", self.refused(**{name: "" for name in caller.MARKERS}))


class Seeing(unittest.TestCase):
    def test_the_chain_runs_from_this_process_up(self) -> None:
        chain = caller.chain_of(os.getpid()) or []
        self.assertEqual([p.pid for p in chain[:2]], [os.getpid(), os.getppid()])

    def test_claude_is_told_from_what_runs_it(self) -> None:
        for command in ("claude", "claude bg-pty-host x", "/a/bin/claude daemon run", "/u/.local/share/claude/versions/2.1.3 -x",
                        "/a/claude.app/Contents/MacOS/claude --x", "node /a/claude-code/cli.js"):
            self.assertTrue(caller.CLAUDE.search(command), command)
        for command in ("/bin/zsh -c claude agents", "vim claude.md", "python3 fleet.py launch claude"):
            self.assertFalse(caller.CLAUDE.search(command), command)


if __name__ == "__main__":
    unittest.main()
