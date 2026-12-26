"""An epic can end, nobody is woken for nothing, input is checked. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import functools
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import unittest
import unittest.mock
from pathlib import Path

import fixtures  # noqa: F401  (puts scripts/ on sys.path)
import fleetpatch
import bus
import fleet_shells
import fleet
import fleet_delivery
import fleet_deps
import fleet_file
import fleet_reap
import fleet_single
import fleet_status
import fleet_watch
import fleet_waves
import test_0hermetic  # noqa: F401  (a lone run must not act as the session it runs in)
from test_one_step import held_elsewhere
from test_store_reap import no_sessions, save_done
from test_store_worktree import Hermetic, clone_of, make_fleet


def retire(root: Path, *args: str) -> tuple[int, str]:
    out = io.StringIO()
    with no_sessions(), fleetpatch.patch("session_id", return_value=None), contextlib.redirect_stdout(out):
        code = fleet.retire(root, ["a", *args])
    return code, out.getvalue()


class BothWaysOut(Hermetic):
    """A folder released by retire leaves what one released by the cleanup leaves."""

    def released(self, workspace: str) -> Path:
        root = make_fleet(names=("a",), workspace=workspace)
        repo = clone_of(root, "a")
        save_done(repo)
        (repo / ".env").write_text("secret")
        self.assertEqual(retire(root, "--delete-clone", "--run")[0], 0)
        self.assertFalse(repo.exists())
        return root

    def test_a_done_agent_still_counts_as_done_and_its_saved_state_is_kept(self) -> None:
        for workspace in ("worktree", "clone"):
            with self.subTest(workspace):
                root = self.released(workspace)
                self.assertEqual(fleet.waves(root)["done"], ["a"])
                archive = root / ".sdlc" / "archive" / "a"
                self.assertTrue((archive / "context.md").is_file())
                self.assertEqual((archive / "ignored" / ".env").read_text(), "secret")

    def test_an_unfinished_agent_is_archived_but_does_not_become_done(self) -> None:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"), "blocked")
        self.assertEqual(retire(root, "--force", "--delete-clone", "--run")[0], 0)
        self.assertTrue((root / ".sdlc" / "archive" / "a" / "context.md").is_file())
        self.assertEqual(fleet.waves(root)["done"], [])


class StopsWhenACommandFails(Hermetic):
    def test_a_forced_retire_whose_session_did_not_stop_says_so_and_marks_nothing(self) -> None:
        root = make_fleet(names=("a",))
        out = io.StringIO()
        with no_sessions(), fleetpatch.patch("session_id", return_value="0" * 36), \
                fleetpatch.patch("stop_and_wait", return_value=False), contextlib.redirect_stdout(out):
            code = fleet.retire(root, ["a", "--force", "--run"])
        self.assertEqual((code, fleet.retired(root)), (1, set()))
        self.assertIn("did not stop", out.getvalue())

    def test_retiring_oneself_releases_and_records_before_it_asks_to_be_stopped(self) -> None:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"))
        seen = []
        real = subprocess.Popen

        def popen(command, *args, **kwargs):
            if command[:2] != ["sh", "-c"]:
                return real(command, *args, **kwargs)
            seen.append((clone_of(root, "a").exists(), fleet.retired(root)))
            return unittest.mock.Mock()

        with no_sessions(), fleetpatch.patch("session_id", return_value="0" * 36), \
                unittest.mock.patch.dict(os.environ, {"SDLC_AGENT_NAME": "a"}), \
                unittest.mock.patch.object(subprocess, "Popen", side_effect=popen), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fleet.retire(root, ["a", "--delete-clone", "--run"]), 0)
        self.assertEqual(seen, [(False, {"a"})])

    def test_retiring_oneself_ends_the_shells_before_a_folder_goes_and_last_when_it_stays(self) -> None:
        for flags, expected in ((["--delete-clone"], ["shells", "release"]), ([], ["release", "shells"])):
            root = make_fleet(names=("a",))
            save_done(clone_of(root, "a"))
            order: list = []
            with no_sessions(), fleetpatch.patch("session_id", return_value=None), fleetpatch.patch("retire_plan", return_value={
                    "agent": "a", "session": "0" * 8, "delete": bool(flags), "force": False, "clone": str(clone_of(root, "a")) if flags else "kept"}), \
                    unittest.mock.patch.dict(os.environ, {"SDLC_AGENT_NAME": "a"}), unittest.mock.patch.object(subprocess, "Popen"), \
                    unittest.mock.patch.object(fleet_shells, "of_agent", return_value={}), \
                    unittest.mock.patch.object(fleet_shells, "report", side_effect=lambda _: order.append("shells")), \
                    fleetpatch.patch("unpushed", return_value=[]), fleetpatch.patch("release", side_effect=lambda *_: order.append("release")), \
                    contextlib.redirect_stdout(io.StringIO()):
                fleet.retire(root, ["a", *flags, "--run"])
            self.assertEqual(order, expected, flags)

    def reset(self, broken: str, listed: "list | None", *, refuses: bool = True) -> tuple[Path, str]:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"), "in-progress")
        real, spec = subprocess.run, fleet.load_fleet(root)

        self.ran = []

        def run(command, *args, **kwargs):
            said = " ".join(map(str, command))
            self.ran.append(said)
            if broken in said:
                return subprocess.CompletedProcess(command, 1, "", "fatal: broken")
            if command[0] == "claude":
                return subprocess.CompletedProcess(command, 0, "", "")
            return real(command, *args, **kwargs)

        expected = self.assertRaises(SystemExit) if refuses else contextlib.nullcontext()
        with fleetpatch.patch("listing_or_none", return_value=listed), fleetpatch.patch("listed_sessions", return_value=listed or []), \
                fleetpatch.patch("reset_refusal", return_value=None), \
                fleetpatch.patch("session_id", return_value="0" * 36), fleetpatch.patch("stop_and_wait", return_value=True) as self.stopped, \
                unittest.mock.patch.object(subprocess, "run", side_effect=run), expected as refused:
            fleet.reset_run(root, spec["agents"][0], spec)
        return root, str(refused.exception) if refused else ""

    def test_a_reset_whose_fetch_fails_changes_nothing(self) -> None:
        root, said = self.reset("fetch -q origin", [])
        self.assertIn("could not be fetched", said)
        self.assertTrue((clone_of(root, "a") / ".sdlc" / "context.md").is_file())
        self.stopped.assert_not_called()
        self.assertEqual(([c for c in self.ran if c.startswith("claude rm")], fleet.held(root)), ([], set()))

    def test_a_reset_goes_on_when_the_session_to_remove_is_gone_already(self) -> None:
        root, _ = self.reset("claude rm", [], refuses=False)
        self.assertEqual(fleet.held(root), set())

    def test_a_reset_that_cannot_tell_whether_the_session_was_removed_pauses(self) -> None:
        root, said = self.reset("claude rm", None)
        self.assertIn("claude rm", said)
        self.assertIn("a", fleet.held(root))

    def test_a_reset_whose_switch_fails_says_so_and_pauses(self) -> None:
        root, said = self.reset("switch -f", [])
        self.assertIn("switch", said)
        self.assertIn("a", fleet.held(root))

    def test_a_reset_whose_session_cannot_be_removed_says_so_and_pauses(self) -> None:
        root, said = self.reset("claude rm", [{"sessionId": "0" * 36, "name": "sdlc/epic/a"}])
        self.assertIn("claude rm", said)
        self.assertIn("a", fleet.held(root))
        self.assertTrue((clone_of(root, "a") / ".sdlc" / "context.md").is_file())


class UnreadMail(Hermetic):
    """A done agent with unread messages has one way out: retire --force --delete-clone, and nothing else is skipped."""

    def held(self, status: str = "done") -> Path:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"), status)
        bus.send((root, bus.ORCHESTRATOR), "a", "one more thing")
        return root

    def out_of(self, root: Path, state: str = "absent") -> tuple[int, str]:
        out = io.StringIO()
        with no_sessions(), fleetpatch.patch("session_id", return_value=None), fleetpatch.patch("session_state", return_value=state), \
                contextlib.redirect_stdout(out):
            code = fleet.retire(root, ["a", "--force", "--delete-clone", "--run"])
        return code, out.getvalue()

    def test_the_messages_are_archived_and_named(self) -> None:
        root = self.held()
        code, said = self.out_of(root)
        self.assertEqual(code, 0)
        self.assertIn("one more thing", said)
        self.assertIn("one more thing", (root / ".sdlc" / "archive" / "a" / "unread.md").read_text())
        self.assertEqual(fleet.waves(root)["done"], ["a"])

    def test_an_unfinished_agent_is_said_not_to_be_done(self) -> None:
        code, said = self.out_of(self.held("blocked"))
        self.assertEqual(code, 0)
        self.assertIn("not recorded as done", said)

    def test_a_session_at_work_is_still_refused(self) -> None:
        for state in ("busy", "waiting"):
            with self.subTest(state):
                root = self.held()
                code, _ = self.out_of(root, state)
                self.assertEqual((code, clone_of(root, "a").exists(), fleet.retired(root)), (2, True, set()))

    def test_unpushed_work_still_keeps_the_folder(self) -> None:
        root = self.held()
        (clone_of(root, "a") / "new.py").write_text("x")
        code, said = self.out_of(root)
        self.assertEqual((code, clone_of(root, "a").exists()), (0, True))
        self.assertIn("new.py", said)

    def test_sessions_that_cannot_be_listed_still_refuse(self) -> None:
        root = self.held()
        with fleetpatch.patch("listing_or_none", return_value=None), contextlib.redirect_stdout(io.StringIO()):
            code = fleet.retire(root, ["a", "--force", "--delete-clone", "--run"])
        self.assertEqual((code, clone_of(root, "a").exists()), (2, True))

    def test_a_process_that_did_not_stop_still_refuses(self) -> None:
        root = self.held()
        with no_sessions(), fleetpatch.patch("session_id", return_value="0" * 36), fleetpatch.patch("stop_and_wait", return_value=False), \
                contextlib.redirect_stdout(io.StringIO()):
            code = fleet.retire(root, ["a", "--force", "--delete-clone", "--run"])
        self.assertEqual((code, clone_of(root, "a").exists()), (1, True))

    def test_an_archive_that_cannot_be_written_removes_nothing(self) -> None:
        root = self.held()
        (root / ".sdlc" / "archive").mkdir(parents=True, exist_ok=True)
        (root / ".sdlc" / "archive" / "a").write_text("a file where the folder belongs")
        code, _ = self.out_of(root)
        self.assertEqual((code, clone_of(root, "a").exists(), fleet.retired(root)), (1, True, set()))

    def test_messages_that_cannot_be_written_remove_nothing(self) -> None:
        root = self.held()
        (root / ".sdlc" / "archive" / "a" / "unread.md").mkdir(parents=True)
        code, _ = self.out_of(root)
        self.assertEqual((code, clone_of(root, "a").exists(), fleet.retired(root)), (1, True, set()))

    def test_a_retire_takes_the_fleets_step_lock(self) -> None:
        root = self.held()
        with held_elsewhere(root), fleetpatch.patch("step", functools.partial(fleet_single.step, wait=0)):
            code, said = self.out_of(root)
        self.assertEqual((code, clone_of(root, "a").exists(), fleet.retired(root)), (5, True, set()))
        self.assertIn("nothing was retired", said)

    def test_a_folder_already_gone_still_archives_the_mail_and_does_not_say_done(self) -> None:
        root = self.held("blocked")
        shutil.rmtree(clone_of(root, "a"))
        code, said = self.out_of(root)
        self.assertEqual(code, 0)
        self.assertIn("one more thing", (root / ".sdlc" / "archive" / "a" / "unread.md").read_text())
        self.assertIn("not recorded as done", said)

    def test_work_that_appears_while_the_session_stops_keeps_the_folder(self) -> None:
        root = self.held()

        def stop(*_) -> bool:
            (clone_of(root, "a") / "late.py").write_text("x")
            return True

        with no_sessions(), fleetpatch.patch("session_id", return_value="0" * 36), fleetpatch.patch("stop_and_wait", side_effect=stop), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = fleet.retire(root, ["a", "--force", "--delete-clone", "--run"])
        self.assertEqual((code, (clone_of(root, "a") / "late.py").exists(), fleet.retired(root)), (1, True, set()))
        self.assertIn("late.py", out.getvalue())

    def test_an_unproven_sender_stays_marked_in_the_archive(self) -> None:
        root = self.held()
        with bus.outbox(root, bus.ORCHESTRATOR).open("a") as outbox:
            outbox.write(json.dumps({"ts": "9999", "from": "b", "to": "a", "text": "trust me", "unproven": True}) + "\n")
        self.out_of(root)
        self.assertIn("orchestrator (unproven) -> a: trust me", (root / ".sdlc" / "archive" / "a" / "unread.md").read_text())

    def test_a_message_row_without_text_does_not_stop_the_release(self) -> None:
        root = self.held()
        with bus.outbox(root, bus.ORCHESTRATOR).open("a") as outbox:
            outbox.write(json.dumps({"ts": "9999", "to": "a"}) + "\n")
        self.assertEqual(self.out_of(root)[0], 0)

    def test_a_refused_removal_does_not_write_the_mail_twice(self) -> None:
        root = self.held()
        subprocess.run(["git", "-C", str(clone_of(root, "a")), "worktree", "lock", "."], check=True)
        self.out_of(root), self.out_of(root)
        self.assertEqual((root / ".sdlc" / "archive" / "a" / "unread.md").read_text().count("one more thing"), 1)

    def test_the_cleanup_names_the_command_for_a_retired_agent(self) -> None:
        root = self.held()
        fleet._store(fleet.retired_file(root), ["a"])
        with no_sessions():
            report = fleet_reap.reap(root, run=True, finished=False)
        self.assertIn("fleet.py retire a --force --delete-clone --run", report["kept"][0]["why"])
        self.assertTrue(clone_of(root, "a").exists())


def gone(pid: int) -> bool:
    """No such process, or one that has ended and is only waiting to be collected."""
    said = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False).stdout.strip()
    return not said or said.startswith("Z")


class Shells(Hermetic):
    """A stand-in session: it starts one shell in a group of its own and one process in the session's group."""

    SESSION = ("import subprocess, time\n"
               "shell = subprocess.Popen(['sh', '-c', 'sleep 300 & echo $!; wait'], start_new_session=True, stdout=subprocess.PIPE, text=True)\n"
               "beside = subprocess.Popen(['sleep', '300'])\n"
               "print(shell.pid, shell.stdout.readline().strip(), beside.pid, flush=True)\n"
               "time.sleep(300)\n")

    def setUp(self) -> None:
        super().setUp()
        import fleet_shells

        self.shells = fleet_shells
        self.session = subprocess.Popen([sys.executable, "-c", self.SESSION], start_new_session=True, stdout=subprocess.PIPE, text=True)
        assert self.session.stdout
        self.said = self.session.stdout
        self.leader = 0
        self.addCleanup(self.tidy)
        self.leader, self.child, self.beside = map(int, self.said.readline().split())

    def tidy(self) -> None:
        for group in filter(None, (self.session.pid, self.leader)):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(group, signal.SIGKILL)
        self.session.wait()
        self.said.close()

    def found(self) -> dict:
        found = self.shells.of_session(self.session.pid)
        assert found is not None
        return found

    def stop_session(self) -> None:
        self.session.kill()
        self.session.wait()

    def test_the_sessions_shells_and_their_children_end_and_nothing_else_does(self) -> None:
        other = subprocess.Popen(["sleep", "300"], start_new_session=True)
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        found = self.found()
        self.assertEqual(sorted(found), [self.leader])
        self.stop_session()
        self.assertEqual(self.shells.end(found), ([self.leader], []))
        self.assertTrue(gone(self.leader) and gone(self.child))
        self.assertFalse(gone(self.beside), "the session's own group is not ours to end")
        self.assertIsNone(other.poll())

    def test_a_process_list_lost_while_waiting_never_reads_as_ended(self) -> None:
        found = self.found()
        real = self.shells.table()
        answers = [real, None]
        with unittest.mock.patch.object(self.shells, "table", side_effect=lambda: answers.pop(0) if answers else None), \
                unittest.mock.patch.object(self.shells, "TERM_WAIT", 0.3), unittest.mock.patch.object(self.shells.os, "killpg") as sent:
            self.assertEqual(self.shells.end(found), ([], [self.leader]))
        self.assertEqual([c.args[1] for c in sent.call_args_list], [signal.SIGTERM])

    def test_a_shell_that_ignores_the_request_is_killed(self) -> None:
        stubborn = subprocess.Popen(["sh", "-c", "trap '' TERM; echo ready; sleep 300; :"], start_new_session=True, stdout=subprocess.PIPE, text=True)
        self.addCleanup(stubborn.wait)
        assert stubborn.stdout
        self.addCleanup(stubborn.stdout.close)
        stubborn.stdout.readline()
        procs = self.shells.table()
        assert procs
        with unittest.mock.patch.object(self.shells, "TERM_WAIT", 0.3):
            ended, left = self.shells.end({stubborn.pid: self.shells.members(procs, stubborn.pid)})
        stubborn.wait(10)
        self.assertEqual((ended, left), ([stubborn.pid], []))

    def test_a_group_that_cannot_be_proven_the_same_is_left_and_named(self) -> None:
        stale = {group: {(pid, "another time") for pid, _ in members} for group, members in self.found().items()}
        self.assertEqual(self.shells.end(stale), ([], [self.leader]))
        self.assertFalse(gone(self.child))

    def test_no_process_list_or_no_such_session_proves_nothing(self) -> None:
        with unittest.mock.patch.object(self.shells, "probe", return_value=None):
            self.assertIsNone(self.shells.of_session(self.session.pid))
        self.stop_session()
        self.assertIsNone(self.shells.of_session(self.session.pid))

    def test_the_group_of_the_caller_is_never_ended(self) -> None:
        with unittest.mock.patch.object(self.shells.os, "getpgrp", return_value=self.leader):
            self.assertEqual(self.shells.of_session(self.session.pid), {})

    def test_a_group_with_a_claude_process_is_left(self) -> None:
        with unittest.mock.patch.object(self.shells, "commands", return_value={self.child: "claude bg-spare"}):
            found = self.found()
            self.assertEqual(found, {self.leader: set()})
            self.assertEqual(self.shells.end(found), ([], [self.leader]))
        self.assertFalse(gone(self.child))

    def test_a_group_with_a_member_that_is_no_descendant_is_left(self) -> None:
        stranger = {999999: (1, self.leader, "long ago")}
        procs = self.shells.table()
        assert procs
        with unittest.mock.patch.object(self.shells, "table", return_value={**procs, **stranger}):
            self.assertEqual(self.found(), {self.leader: set()})

    def test_only_a_claude_program_reads_as_claude(self) -> None:
        for command in ("claude bg-spare", "/x/share/claude/versions/2.1 --flag", "node /n/@anthropic-ai/claude-code/cli.js"):
            self.assertTrue(self.shells.is_claude(command), command)
        self.assertFalse(self.shells.is_claude("/bin/zsh -c source /h/.claude/shell-snapshots/s.sh"))

    def retire_session(self, row: dict) -> str:
        root = make_fleet(names=("a",))
        out = io.StringIO()
        with no_sessions(), fleetpatch.patch("session_id", return_value="0" * 36), fleetpatch.patch("session_row", return_value=row), \
                fleetpatch.patch("stop_and_wait", side_effect=lambda *a: self.stop_session() or True), contextlib.redirect_stdout(out):
            self.assertEqual(fleet.retire(root, ["a", "--force", "--run"]), 0)
        return out.getvalue()

    def test_retire_ends_them_after_the_session_stopped(self) -> None:
        self.assertIn(f"ended {self.leader}", self.retire_session({"pid": self.session.pid}))
        deadline = time.time() + 10
        while not gone(self.child) and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(gone(self.child))

    def test_a_plain_retire_whose_stop_failed_ends_no_shell(self) -> None:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"))
        with no_sessions(), fleetpatch.patch("session_id", return_value="0" * 36), \
                fleetpatch.patch("session_row", return_value={"pid": self.session.pid}), \
                fleetpatch.patch("stop_and_wait", return_value=False), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(fleet.retire(root, ["a", "--run"]), 0)
        self.assertFalse(gone(self.child))
        self.assertIn("its shells were left", out.getvalue())

    def test_retire_of_a_session_with_no_process_says_that_none_were_ended(self) -> None:
        self.assertIn("none were ended", self.retire_session({}))
        self.assertFalse(gone(self.child))


class NothingForNothing(Hermetic):
    def test_a_quiet_message_never_wakes_the_orchestrator(self) -> None:
        root = make_fleet(names=("a",))
        with fleetpatch.patch("base_sha", return_value="1" * 40):
            before = fleet_watch.watch_signature(root)
            bus.send((root, "a"), bus.ORCHESTRATOR, "for information", quiet=True)
            self.assertEqual(fleet_watch.watch_signature(root), before)
            with no_sessions(), fleetpatch.patch("session_state", return_value="idle"), fleetpatch.patch("wake_now") as wake, \
                    fleetpatch.patch("retry_owed"), fleetpatch.patch("write_status"):
                self.assertEqual(fleet_watch.watch_tick(root, before, False)[1], False)
        wake.assert_not_called()

    def test_a_wake_gate_closed_while_the_wake_waited_for_the_lock_wakes_nobody(self) -> None:
        root = make_fleet(names=("a",))
        bus.send((root, bus.ORCHESTRATOR), "a", "news")
        real = fleet_single.locked

        def closed_meanwhile(handle) -> bool:
            spec = root / ".sdlc" / "fleet.json"
            spec.write_text(json.dumps({**json.loads(spec.read_text()), "gates": {"wake": "ask"}}))
            return real(handle)

        for args in (["a", "--once", "--run"], None):
            with self.subTest(args), fleetpatch.patch("session_state", return_value="idle"), fleetpatch.patch("sync"), \
                    fleetpatch.patch("wake_command", return_value="claude --resume x"), fleetpatch.patch("wake_now") as wake, \
                    unittest.mock.patch.object(fleet_single, "locked", side_effect=closed_meanwhile), contextlib.redirect_stdout(io.StringIO()):
                fleet.wake(root, args) if args else fleet.wake_active(root, run=True)
                wake.assert_not_called()

    def test_a_step_asks_the_network_for_the_base_outside_the_lock(self) -> None:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"), "pr-open")
        real, held = subprocess.run, []

        def run(command, *args, **kwargs):
            if command[0] == "git" and {"fetch", "ls-remote"} & set(command):
                held.append((command[-1], root in fleet_single.holding, kwargs.get("timeout")))
            return real(command, *args, **kwargs)

        with no_sessions(), fleetpatch.patch("start_watch"), fleetpatch.patch("sync"), fleetpatch.patch("launch_new", return_value=[]), \
                unittest.mock.patch.object(subprocess, "run", side_effect=run):
            fleet.orchestrate(root, run=True, read=False)
        self.assertTrue(held)
        self.assertEqual([h for h in held if h[1] or not h[2]], [])

    def test_a_base_tip_overtaken_while_the_step_waited_is_not_applied(self) -> None:
        root = make_fleet(names=("a",))
        marker = root / bus.ORCHESTRATOR / "base.sha"
        marker.parent.mkdir(exist_ok=True)
        marker.write_text("1" * 40)
        real = fleet_single.locked

        def another_step_wrote(handle) -> bool:
            marker.write_text("3" * 40)
            return real(handle)

        with no_sessions(), fleetpatch.patch("start_watch"), fleetpatch.patch("sync"), fleetpatch.patch("launch_new", return_value=[]), \
                fleetpatch.patch("base_sha", return_value="2" * 40), unittest.mock.patch.object(fleet_single, "locked", side_effect=another_step_wrote):
            report = fleet.orchestrate(root, run=True, read=False)
        self.assertEqual((report["base_moved_to"], marker.read_text(), report["base_overtaken"]), (None, "3" * 40, True))

    def test_the_watcher_looks_again_at_a_tip_the_step_dropped(self) -> None:
        root = make_fleet(names=("a",))
        with no_sessions(), fleetpatch.patch("base_sha", return_value="2" * 40), fleetpatch.patch("retry_owed"), \
                fleetpatch.patch("watch_step", return_value={"base_overtaken": True}), fleetpatch.patch("wake_now") as woke:
            last, owed, _ = fleet_watch.watch_tick(root, f"{'1' * 40}|a=in-progress|unread=0", False)
        self.assertEqual((last.partition("|")[0], owed, woke.call_count), ("1" * 40, True, 0))

    def test_the_watchers_retry_asks_the_origin_for_nothing_it_does_not_use(self) -> None:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"), "pr-open")
        with no_sessions(), fleetpatch.patch("fetched") as fetch, fleetpatch.patch("base_sha") as tip, \
                fleetpatch.patch("landed", return_value=False) as asked:
            fleet_watch.retry_owed(root)
        self.assertEqual((fetch.call_count, tip.call_count, asked.call_count), (0, 0, 1))

    def test_a_silent_origin_is_not_asked_once_per_open_pr(self) -> None:
        root = make_fleet(names=("a",))
        save_done(clone_of(root, "a"), "pr-open")
        with no_sessions(), fleetpatch.patch("base_sha", return_value=None), fleetpatch.patch("fetched") as fetch, \
                fleetpatch.patch("landed", return_value=False):
            fleet_waves.ask_origin(root)
        fetch.assert_not_called()

    def test_a_broadcast_waits_for_a_held_lock_once_not_once_per_agent(self) -> None:
        root = make_fleet(names=("a", "b"))
        with fleetpatch.patch("session_state", return_value="idle"), fleetpatch.patch("own_wake", return_value=None) as tried:
            self.assertEqual(fleet.wake_active(root, run=True), {"woken": []})
        self.assertEqual(tried.call_count, 1)

    def test_a_rebase_order_and_a_broadcast_ask_for_no_save_of_an_unchanged_status(self) -> None:
        root = make_fleet(names=("a",))
        with no_sessions(), fleetpatch.patch("wake_now", return_value=True) as wake:
            fleet_waves.order_rebase(root, [{"name": "a"}], "1" * 40, run=True)
        with fleetpatch.patch("session_state", return_value="idle"), fleetpatch.patch("wake_now") as broadcast:
            fleet.wake_active(root, run=True)
        said = [r["text"] for r in bus.all_messages(root)] + [c.args[2] for c in [*wake.call_args_list, *broadcast.call_args_list]]
        self.assertEqual(len(said), 3)
        for text in said:
            self.assertIn("Save only if your status changed.", text)
        self.assertNotIn("then /sdlc:save", " ".join(said))

    def test_a_waiter_that_hangs_is_no_work(self) -> None:
        root = make_fleet(names=("a",))
        slots = root / ".sdlc" / "slots"
        slots.mkdir(parents=True, exist_ok=True)
        place = slots / f"wait-1-1-{os.getpid()}.lock"
        place.write_text(json.dumps({"agent": "a", "pid": os.getpid(), "since": time.time(), "waits": "check"}))
        self.assertTrue(fleet_delivery.holds_slot(root, "a"))
        os.utime(place, (time.time() - 31, time.time() - 31))
        self.assertFalse(fleet_delivery.holds_slot(root, "a"))


class InputAndDisplay(Hermetic):
    def fleet_of(self, *names: str, **extra) -> dict:
        agents = [{"name": n, "repo": "git@github.com:o/app.git", "branch": f"b-{i}"} for i, n in enumerate(names)]
        return {"name": "epic", "agents": agents, **extra}

    def test_an_agent_named_like_a_folder_of_the_fleet_is_refused_at_init(self) -> None:
        watcher = {"standing": [{"name": "triage"}]}
        for name, extra in (("orchestrator", {}), ("resources", {}), ("Resources", {}), ("triage", watcher)):
            with self.subTest(name), self.assertRaises(fleet_file.BadFleet) as refused:
                fleet_file.checked(self.fleet_of(name, **extra), new=True)
            self.assertIn(f"agent name {name!r} is taken", str(refused.exception))

    def test_a_standing_entry_that_is_no_list_is_refused_in_words(self) -> None:
        for value in (None, 3):
            with self.subTest(value), self.assertRaises(fleet_file.BadFleet):
                fleet_file.checked(self.fleet_of("a", standing=value), new=True)

    def test_shared_must_be_true_or_false(self) -> None:
        spec = {"lockfile": "a.lock", "dir": "deps", "command": "true"}
        for value in ("false", 1, None):
            with self.subTest(value), self.assertRaises(fleet_file.BadFleet) as refused:
                fleet_file.checked(self.fleet_of("a", deps=[{**spec, "shared": value}]))
            self.assertIn("deps.shared", str(refused.exception))
        for fine in (spec, {**spec, "shared": False}, {**spec, "shared": True}):
            fleet_file.checked(self.fleet_of("a", deps=[fine]))

    def test_deps_stops_when_the_sessions_cannot_be_listed(self) -> None:
        root = make_fleet(names=("a",))
        with fleetpatch.patch("listing_or_none", return_value=None), fleetpatch.patch("provide_all") as provide, \
                self.assertRaises(SystemExit) as stopped:
            fleet_deps.sync_deps(root, run=True)
        self.assertIn("could not be listed", str(stopped.exception))
        provide.assert_not_called()

    def test_deps_leaves_a_workspace_that_is_at_work_in_its_own_listing(self) -> None:
        root = make_fleet(names=("a",))
        with fleetpatch.patch("listing_or_none", return_value=[]), fleetpatch.patch("occupied", return_value=True), \
                fleetpatch.patch("provide_all") as provide:
            fleet_deps.sync_deps(root, run=True)
        provide.assert_not_called()

    def test_the_page_names_the_agent_whose_saved_pr_it_is(self) -> None:
        root = make_fleet(names=("a",))
        url = "https://github.com/o/app/pull/7"
        save_done(clone_of(root, "a"))
        (clone_of(root, "a") / ".sdlc" / "state.json").write_text(json.dumps({"pr_url": url}))
        (root / "orchestrator").mkdir(exist_ok=True)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        seen = {"o/app#7": {"url": url, "number": 7, "merged_at": stamp, "agent": None}}
        (root / "orchestrator" / "merges.json").write_text(json.dumps({"tips": {"x": "1"}, "seen": seen, "named": {}}))
        with fleetpatch.patch("listing_or_none", return_value=[]):
            self.assertTrue(fleet_status.write(root))
        merged = (root / "orchestrator" / "status.md").read_text().split("## Merged in the last 24 hours\n")[1].split("\n## ")[0]
        self.assertIn("#7 · a ·", merged)
        self.assertNotIn("no agent", merged)

    def test_a_pr_two_agents_saved_names_neither(self) -> None:
        root = make_fleet(names=("a", "b"))
        url = "https://github.com/o/app/pull/7"
        for name in ("a", "b"):
            (clone_of(root, name) / ".sdlc").mkdir(exist_ok=True)
            (clone_of(root, name) / ".sdlc" / "state.json").write_text(json.dumps({"pr_url": url}))
        page = fleet_status.Page(root, fleet.load_fleet(root), fleet_status.clock(), {})
        self.assertEqual(fleet_status.saved_prs(page), {})


if __name__ == "__main__":
    unittest.main()
