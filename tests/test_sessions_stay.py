"""Sessions stay alive and visible. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from test_fleet_slices import clone_dir, fleet, make_root
import bus  # noqa: E402
import fleetpatch  # noqa: E402
from fleet_core import reaped_file  # noqa: E402
import fleet_sessions  # noqa: E402
import fleet_wakes  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def setUpModule() -> None:
    """Rows written by wakes and hooks go to a scratch folder, never the developer's log."""
    scratch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()})
    scratch.start()
    unittest.addModuleCleanup(scratch.stop)


class StopDelivers(unittest.TestCase):
    def stop(self, root: Path, who: str) -> str:
        env = {**os.environ, "SDLC_FLEET_ROOT": str(root), "SDLC_AGENT_NAME": who, "SDLC_AGENT_WORKSPACE": str(root / who)}
        return subprocess.run([sys.executable, str(SCRIPTS / "stopgate.py")], input="{}", capture_output=True, text=True, env=env).stdout

    def test_unread_messages_block_the_end_of_a_turn_once_and_are_shown(self) -> None:
        for who, sender in (("api", "orchestrator"), ("orchestrator", "api")):
            root = make_root()
            (root / who).mkdir(exist_ok=True)
            bus.send((root, sender), who, "read me")
            first = json.loads(self.stop(root, who))
            self.assertEqual(first["decision"], "block", who)
            self.assertIn("read me", first["reason"])
            self.assertEqual(self.stop(root, who), "", "read now, so the turn may end")

    def test_a_done_or_paused_agent_still_gets_its_messages(self) -> None:
        root = make_root()
        (clone_dir(root) / "context.md").write_text("**Status**: done\n")
        fleet._store(fleet.held_file(root), ["api"])
        bus.send((root, "orchestrator"), "api", "you are paused")
        self.assertIn("you are paused", self.stop(root, "api"))


SID = "aaaaaaaa-1111-2222-3333-444444444444"


def row(status: str = "idle", **extra) -> dict:
    return {"sessionId": SID, "id": SID[:8], "name": "sdlc/epic/api", "status": status, "pid": os.getpid(), **extra}


def agent_root(status: str) -> Path:
    root = make_root()
    (clone_dir(root) / "context.md").write_text(f"**Status**: {status}\n")
    return root


class RetireKeeps(unittest.TestCase):
    def retire(self, root, *args, rows=None, env=None):
        out, calls = io.StringIO(), []

        def fake(command, *a, **k):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, "", "")

        with fleetpatch.patch("listed_sessions", return_value=rows or [row()]), fleetpatch.patch("stop_and_wait", return_value=True), \
                unittest.mock.patch.object(fleet.subprocess, "run", side_effect=fake), unittest.mock.patch.object(fleet.subprocess, "Popen", side_effect=fake), \
                unittest.mock.patch.dict(os.environ, env or {}), contextlib.redirect_stdout(out):
            code = fleet.retire(root, ["api", *args])
        return code, out.getvalue(), " ".join(str(c) for c in calls)

    def test_retire_never_removes_the_session_from_the_view(self) -> None:
        for env in ({}, {"SDLC_AGENT_NAME": "api"}):
            code, _, calls = self.retire(agent_root("done"), "--run", env=env)
            self.assertEqual(code, 0)
            self.assertNotIn("'rm'", calls)
            self.assertNotIn("claude rm", calls)

    def test_refused_while_unread_busy_or_not_saved_done(self) -> None:
        unread = agent_root("done")
        bus.send((unread, "orchestrator"), "api", "one more thing")
        for root, rows, why in ((unread, None, "unread"), (agent_root("done"), [row("busy")], "busy"), (agent_root("pr-open"), None, "not done")):
            with fleetpatch.patch("merged_on_github", return_value=True):  # GitHub says merged; the agent has not saved done
                code, out, _ = self.retire(root, "--run", rows=rows)
            self.assertEqual(code, 2, why)
            self.assertIn(why, out)
            self.assertEqual(fleet.retired(root), set())
            self.assertEqual(self.retire(root, "--run", "--force", rows=rows)[0], 0, "the human can still force it")

    def test_a_session_waiting_on_a_human_is_not_retired(self) -> None:
        root = agent_root("done")
        code, out, _ = self.retire(root, "--run", rows=[row("waiting")])
        self.assertEqual(code, 2)
        self.assertIn("waiting on a human", out)

    def test_a_retired_agent_stays_listed_and_marked(self) -> None:
        root = agent_root("done")
        self.retire(root, "--run")
        with fleetpatch.patch("listed_sessions", return_value=[row()]):
            self.assertIn("done (retired)", fleet.agents_table(root))
            self.assertTrue(fleet.status_report(root)["agents"][0]["retired"])

    def test_only_prune_done_removes_sessions_and_only_of_agents_that_saved_done(self) -> None:
        with fleetpatch.patch("listed_sessions", return_value=[row()]), fleetpatch.patch("merged_on_github", return_value=True):
            self.assertEqual(fleet.prune_victims(agent_root("pr-open"), finished=True), [])
            self.assertEqual(fleet.prune_victims(agent_root("done"), finished=True), [SID[:8]])
            unread = agent_root("done")
            bus.send((unread, "orchestrator"), "api", "x")
            self.assertEqual(fleet.prune_victims(unread, finished=True), [])

    def test_orchestrate_never_removes_finished_sessions(self) -> None:
        with fleetpatch.patch("prune", return_value={}) as prune, fleetpatch.patch("listed_sessions", return_value=[]), \
                fleetpatch.patch("base_sha", return_value=None), fleetpatch.patch("merged_on_github", return_value=True):
            fleet.orchestrate(agent_root("done"), run=False)
        self.assertFalse(prune.call_args.kwargs["finished"])


class WakeOnce(unittest.TestCase):
    """The ledger's once-per-reason rule; every live session here is overdue and past its cooldown (test_not_restarted has those)."""

    def setUp(self) -> None:
        for name, value in (("overdue", "unread too long"), ("cooling", False), ("confirm_gone", True)):
            patched = fleetpatch.patch(name, return_value=value)
            patched.__enter__()
            self.addCleanup(patched.__exit__, None, None, None)

    def wake(self, root, keys, *, state="idle", resumed="sent"):
        with fleetpatch.patch("session_state", return_value=state), fleetpatch.patch("wake_command", return_value="true"), \
                fleetpatch.patch("stop_and_wait", return_value=True) as stop, fleetpatch.patch("resume_with", return_value=resumed) as resume:
            result = fleet_sessions.attempt_wake(root, "api", "go", keys)
        return result, stop.call_count, resume.call_count

    def test_one_reason_wakes_once_and_a_new_reason_wakes_again(self) -> None:
        root = make_root()
        self.assertEqual(self.wake(root, ["unread:1"]), ("sent", 1, 1))
        self.assertEqual(self.wake(root, ["unread:1"]), ("repeat", 0, 0))
        self.assertEqual(self.wake(root, ["unread:1", "landed:x"]), ("sent", 1, 1))
        self.assertEqual(self.wake(root, []), ("sent", 1, 1), "a wake typed by a human has no key")

    def test_a_key_stops_a_live_session_once_even_when_the_resume_failed(self) -> None:
        root = make_root()
        self.assertEqual(self.wake(root, ["unread:1"], resumed="failed"), ("failed", 1, 1))
        self.assertEqual(self.wake(root, ["unread:1"]), ("repeat", 0, 0), "still live: not stopped twice")
        self.assertEqual(self.wake(root, ["unread:1"], state="stopped"), ("sent", 0, 1), "no process: resumed without a stop")

    def later(self, seconds: float):
        return unittest.mock.patch.object(fleet_wakes.time, "time", return_value=fleet_wakes.time.time() + seconds)

    def test_a_resume_that_did_not_stick_is_retried_with_backoff_and_the_owner_told_once(self) -> None:
        root = make_root()
        with fleetpatch.patch("tell_owner") as told:
            self.assertEqual(self.wake(root, ["unread:1"])[0], "sent")
            with self.later(800):
                self.assertEqual(self.wake(root, ["unread:1"], state="stopped")[0], "repeat", "within 15 min")
            with self.later(960):
                self.assertEqual(self.wake(root, ["unread:1"]), ("repeat", 0, 0), "a live session is never stopped again")
                self.assertEqual(self.wake(root, ["unread:1"], state="busy")[0], "busy")
                self.assertEqual(self.wake(root, ["unread:1"], state="stopped"), ("sent", 0, 1))
            told.assert_not_called()
            with self.later(960 + 1700):
                self.assertEqual(self.wake(root, ["unread:1"], state="stopped")[0], "repeat", "the wait doubled")
            for at in (960 + 1900, 960 + 1900 + 3700, 960 + 1900 + 3700 + 7300):
                with self.later(at):
                    self.assertEqual(self.wake(root, ["unread:1"], state="stopped")[0], "sent", at)
        told.assert_called_once()
        self.assertIn("api cannot be reached", told.call_args.args[1])

    def test_a_cleaned_away_agent_is_done_and_never_woken(self) -> None:
        root = make_root()
        fleet._store(reaped_file(root), {"api": {"pr": None}})
        bus.send((root, "orchestrator"), "api", "hi")
        self.assertEqual(self.wake(root, ["unread:1"]), ("cleaned", 0, 0))
        self.assertEqual(fleet_wakes.done_reasons(root, "api"), [])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(fleet.wake(root, ["api", "--run"]), 2)
        self.assertIn("fleet.py reset api --run", out.getvalue())

    def test_a_wake_in_progress_locks_out_a_second_one(self) -> None:
        root = make_root()
        with fleet_wakes.lock(root, "api") as mine:
            self.assertTrue(mine)
            self.assertEqual(self.wake(root, ["unread:1"]), ("locked", 0, 0))

    def test_a_session_waiting_on_a_human_is_never_stopped(self) -> None:
        root = make_root()
        with fleetpatch.patch("alive", return_value=True):
            self.assertEqual(fleet.session_state(root, "api", [row("waiting")]), "waiting")
        self.assertEqual(self.wake(root, ["unread:1"], state="waiting"), ("waiting", 0, 0))

    def test_message_broadcast_and_orchestrate_share_one_wake(self) -> None:
        root = agent_root("in-progress")
        bus.send((root, "orchestrator"), "all", "base moved")
        with fleetpatch.patch("session_state", return_value="idle"), fleetpatch.patch("wake_command", return_value="true"), \
                fleetpatch.patch("stop_and_wait", return_value=True), fleetpatch.patch("resume_with", return_value="sent") as resume, \
                contextlib.redirect_stdout(io.StringIO()):
            fleet.wake(root, ["api", "new message", "--once", "--run"])
            fleet.wake_active(root, run=True)
            fleet.wake_waiting(root, fleet.waves(root), run=True)
        self.assertEqual(resume.call_count, 1)


class Ring(unittest.TestCase):
    """An idle live session is reached by the sender's SendMessage; stop-and-resume is only the fallback."""

    def ring(self, root, state="idle", **env):
        with fleetpatch.patch("session_state", return_value=state), \
                unittest.mock.patch.dict(os.environ, {"CLAUDECODE": "1", **env}):
            return fleet_wakes.ring(root, "api")

    def test_an_idle_recipient_is_rung_and_not_stopped_until_the_grace_ends(self) -> None:
        root = make_root({"message": "auto"})
        bus.send((root, "orchestrator"), "api", "hi")
        self.assertIn('to="sdlc/epic/api"', self.ring(root))
        keys = [fleet_wakes.unread_key(root, "api")]
        self.assertTrue(fleet_wakes.spent(root, "api", keys, "idle"))
        with unittest.mock.patch.object(fleet_wakes.time, "time", return_value=fleet_wakes.time.time() + fleet_wakes.RING_GRACE + 1):
            self.assertFalse(fleet_wakes.spent(root, "api", keys, "idle"), "still unread later: fall back to stop-and-resume")

    def test_nothing_is_rung_when_busy_stopped_or_messages_need_a_yes(self) -> None:
        for gates, state in (({"message": "auto"}, "busy"), ({"message": "auto"}, "stopped"), ({"message": "ask"}, "idle")):
            root = make_root(gates)
            bus.send((root, "orchestrator"), "api", "hi")
            self.assertIsNone(self.ring(root, state), (gates, state))

    def test_a_paused_or_retired_agent_is_never_rung(self) -> None:
        for listing in (fleet.held_file, fleet.retired_file):
            root = make_root({"message": "auto"})
            bus.send((root, "orchestrator"), "api", "hi")
            fleet._store(listing(root), ["api"])
            self.assertIsNone(self.ring(root), listing.__name__)


PR = "https://github.com/o/r/pull/3"


def git(repo: Path, *args: str) -> str:
    command = ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


class MergedReadsDone(unittest.TestCase):
    def status(self, saved: str, *, newer: bool = False, new_file: bool = False, context: str = f"**PR**: {PR}\n") -> str:
        root = make_root()
        repo = clone_dir(root).parent
        git(repo, "init", "-q")
        (repo / ".git" / "info" / "exclude").write_text(".sdlc\n")
        git(repo, "commit", "-q", "--allow-empty", "-m", "the merged work")
        head = git(repo, "rev-parse", "HEAD")
        if newer:
            git(repo, "commit", "-q", "--allow-empty", "-m", "follow-up")
        if new_file:
            (repo / "test_new.py").write_text("x")
        (repo / ".sdlc" / "context.md").write_text(f"**Status**: {saved}\n{context}")
        with fleetpatch.patch("merged_on_github", return_value=True), fleetpatch.patch("gh_out", return_value=head):
            return fleet.read_status(root, fleet.load_fleet(root)["agents"][0])["status"]

    def test_blocked_or_in_progress_with_a_merged_pr_and_nothing_newer_is_done(self) -> None:
        for saved in ("blocked", "blocked:merge", "in-progress"):
            self.assertEqual(self.status(saved), "done", saved)

    def test_follow_up_commits_or_a_url_merely_mentioned_keep_the_saved_status(self) -> None:
        self.assertEqual(self.status("in-progress", newer=True), "in-progress")
        self.assertEqual(self.status("blocked", context=f"waiting on {PR}\n"), "blocked")
        self.assertEqual(self.status("in-progress", new_file=True), "in-progress")


class WatcherRetries(unittest.TestCase):
    def tick(self, root, rows):
        with fleetpatch.patch("listed_sessions", return_value=rows), fleetpatch.patch("alive", return_value=True), \
                fleetpatch.patch("base_sha", return_value=None), fleetpatch.patch("merged_on_github", return_value=True), \
                fleetpatch.patch("wake_now", return_value=True) as wake:
            last = fleet.watch_signature(root)
            fleet.watch_tick(root, last, False)
        return [(c.args[1], c.args[3] if len(c.args) > 3 else []) for c in wake.call_args_list]

    def test_owed_wakes_are_retried_on_a_quiet_tick(self) -> None:
        root = agent_root("in-progress")
        bus.send((root, "orchestrator"), "api", "still unread")
        self.assertEqual([name for name, _ in self.tick(root, [row()])], ["api"])
        orchestrator = make_root()
        bus.send((orchestrator, "api"), "orchestrator", "report")
        idle = {**row(), "sessionId": "bbbbbbbb-1", "name": "sdlc/epic/orchestrator"}
        self.assertIn("orchestrator", [name for name, _ in self.tick(orchestrator, [idle])])

    def test_a_merged_agent_that_never_saved_done_is_told_to_finish(self) -> None:
        root = agent_root("pr-open")
        (clone_dir(root) / "context.md").write_text(f"**Status**: pr-open\n**PR**: {PR}\n")
        self.assertEqual(self.tick(root, [row()]), [("api", [f"landed:{PR}"])])
        self.assertEqual(self.tick(agent_root("done"), [row()]), [])

    def test_the_orchestrator_waiting_on_a_human_raises_the_alarm(self) -> None:
        root = make_root()
        waiting = {**row("waiting"), "name": "sdlc/epic/orchestrator", "waitingFor": "permission"}
        with fleetpatch.patch("quiet_seconds", return_value=fleet.STALL_SECONDS + 1), fleetpatch.patch("log_for_owner") as logged, \
                fleetpatch.patch("tell_owner") as told:
            self.assertEqual(fleet.stall_alarms(root, [waiting]), ["orchestrator"])
        logged.assert_called_once()
        told.assert_not_called()  # on its bus it would wake the session that waits

    def test_a_session_with_no_process_shows_as_resting(self) -> None:
        with fleetpatch.patch("listed_sessions", return_value=[row(pid=None)]):
            self.assertIn("resting", fleet.agents_table(make_root()))


if __name__ == "__main__":
    unittest.main()
