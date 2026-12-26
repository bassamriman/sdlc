"""What takes the room is shown, job folders and session records included, and nothing of it is deleted.
Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import builtins
import contextlib
import io
import json
import os
import pwd
import re
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

import fleetpatch  # isort: skip  (first: it puts scripts/ on the path)
import test_0hermetic  # noqa: F401  # isort: skip  (HOME is a scratch folder before anything reads it)

import bus
import fleet
import fleet_disk
import fleet_lifecycle
import fleet_reap
import fleet_status_waits
import fleet_wakes
from test_store_disk import disk, set_limits
from test_store_reap import no_sessions, save_done
from test_store_worktree import Hermetic, clone_of, git, make_fleet

MB = 1024 ** 2
REAL_CLAUDE = os.path.realpath(os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".claude"))


def sid_of(n: int) -> str:
    return f"{n:08x}-0000-0000-0000-000000000000"


def fill(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def slug(path: Path) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", str(path.resolve()))


class Claude(Hermetic):
    """A private ~/.claude, reached through the one place the code asks for it."""

    def setUp(self) -> None:
        super().setUp()
        self.home = Path(tempfile.mkdtemp()).resolve()
        patched = unittest.mock.patch.dict(os.environ, {"SDLC_JOBS_DIR": str(self.home / "jobs")})
        patched.start()
        self.addCleanup(patched.stop)
        unused = fleetpatch.patch("listing_or_none", return_value=[])
        unused.__enter__()
        self.addCleanup(unused.__exit__, None, None, None)

    def job(self, n: int, name: str, size: int, cwd: str = "") -> Path:
        folder = self.home / "jobs" / sid_of(n)[:8]
        fill(folder / "tmp" / "big", size)
        (folder / "state.json").write_text(json.dumps({"name": name, "sessionId": sid_of(n), "cwd": cwd}))
        return folder

    def record(self, n: int, size: int, project: str = "some-project") -> None:
        fill(self.home / "projects" / project / f"{sid_of(n)}.jsonl", size)
        fill(self.home / "projects" / project / sid_of(n) / "subagents" / "a.jsonl", size)


def line(report: dict, start: str) -> str:
    return next(row for row in report["report"] if row.startswith(start))


class Show(Claude):
    def test_each_agent_has_its_job_folder_and_record_earlier_sessions_included(self) -> None:
        root = make_fleet()
        self.job(1, "sdlc/epic/a", 2 * MB)
        self.job(2, "sdlc/epic/a", 3 * MB)  # an earlier session of the same name
        self.record(1, MB)
        self.record(2, MB)
        self.job(3, "renamed by someone", MB)  # found by the saved session id
        (root / "orchestrator").mkdir(exist_ok=True)
        (root / "orchestrator" / "sessions.json").write_text(json.dumps({"b": sid_of(3)}))
        report = fleet_disk.du(root)
        a, b = report["agents"]["a"], report["agents"]["b"]
        self.assertGreaterEqual(a["job_bytes"], 5 * MB)
        self.assertGreaterEqual(a["record_bytes"], 4 * MB)
        self.assertGreaterEqual(b["job_bytes"], MB)
        self.assertEqual(a["all_bytes"], a["bytes"] + a["job_bytes"] + a["record_bytes"])
        self.assertGreaterEqual(report["all_bytes"], a["all_bytes"] + b["all_bytes"])
        self.assertEqual(list(report["agents"]), ["a", "b"])
        self.assertIn("job folder", line(report, "a "))

    def test_a_record_left_in_the_agents_own_workspace_is_the_agents(self) -> None:
        root = make_fleet()
        self.record(7, MB, slug(clone_of(root, "a")))  # its job record is gone
        self.assertGreaterEqual(fleet_disk.du(root)["agents"]["a"]["record_bytes"], 2 * MB)

    def test_lines_are_sorted_by_size_the_orchestrator_and_shared_too(self) -> None:
        root = make_fleet()
        self.job(1, "sdlc/epic/orchestrator", 20 * MB, str(root))
        self.job(2, "sdlc/epic/b", 30 * MB)
        self.job(3, "sdlc/epic/a", 10 * MB)
        report = fleet_disk.du(root)
        rows = [row.split()[0] for row in report["report"][1:] if not row.startswith(("other", "job folders", "and "))]
        self.assertEqual(rows, ["b", "orchestrator", "a"])

    def test_sessions_of_no_agent_are_one_line_with_no_name(self) -> None:
        root = make_fleet()
        self.job(4, "sdlc/other-fleet/a", 3 * MB)
        self.job(5, "a private title", MB)
        self.job(6, "sdlc/epic/a", MB, "/somewhere/else")  # a fleet of the same name elsewhere
        self.record(4, MB, "their-project")
        report = fleet_disk.du(root)
        self.assertGreaterEqual(report["other_sessions"]["job_bytes"], 5 * MB)
        self.assertGreaterEqual(report["other_sessions"]["record_bytes"], 2 * MB)
        self.assertEqual(report["agents"]["a"]["job_bytes"], 0)
        text = "\n".join(report["report"])
        for name in ("other-fleet", "private title", "their-project", sid_of(4)[:8]):
            self.assertNotIn(name, text)
        self.assertEqual(len([r for r in report["report"] if r.startswith("other sessions")]), 1)

    def test_a_folder_that_vanishes_while_it_is_read_is_skipped(self) -> None:
        root = make_fleet()
        folder = self.job(1, "sdlc/epic/a", 2 * MB)
        real = os.scandir

        def gone(path):
            if str(path) == str(folder / "tmp"):
                raise FileNotFoundError(path)
            return real(path)

        with unittest.mock.patch.object(fleet_disk.os, "scandir", gone):
            self.assertLess(fleet_disk.du(root)["agents"]["a"]["job_bytes"], MB)

    def test_what_was_never_read_says_not_measured_and_is_not_sorted_as_small(self) -> None:
        root = make_fleet()
        self.job(1, "sdlc/epic/a", MB)
        self.job(2, "not ours", MB)
        with unittest.mock.patch.object(fleet_disk, "DU_SECONDS", -1):
            report = fleet_disk.du(root)
        self.assertNotIn("at least 0 B", "\n".join(report["report"]))
        for start in ("a ", "b ", "shared", "other sessions"):
            self.assertIn("not measured", line(report, start))
        self.assertTrue(report["agents"]["a"]["at_least"])

    def slow_job_folders(self, root: Path, seconds: float) -> dict:
        """du on a clock that moves one second for each folder opened under the job folders."""
        spent, real = [0.0], os.scandir

        def opened(path):
            if str(path).startswith(str(self.home / "jobs") + os.sep):
                spent[0] += 1
            return real(path)

        with unittest.mock.patch.object(fleet_disk.os, "scandir", opened), \
                unittest.mock.patch.object(fleet_disk, "clock", lambda: spent[0]), \
                unittest.mock.patch.object(fleet_disk, "DU_SECONDS", seconds):
            return fleet_disk.du(root)

    def test_a_big_job_folder_cannot_starve_the_others(self) -> None:
        root = make_fleet()
        big = self.job(1, "sdlc/epic/a", 1)
        for d in range(400):
            fill(big / "tmp" / str(d) / "f", 1)
        self.job(2, "sdlc/epic/b", 6 * MB)
        report = self.slow_job_folders(root, 100)
        self.assertTrue(report["agents"]["a"]["at_least"])
        self.assertFalse(report["agents"]["b"]["at_least"])
        self.assertGreaterEqual(report["agents"]["b"]["job_bytes"], 6 * MB)

    def test_long_names_keep_their_distance_from_the_number(self) -> None:
        root = make_fleet(names=("models-projectiles", "b"))
        report = fleet_disk.du(root)
        self.assertRegex(line(report, "models-projectiles"), r"^models-projectiles +\d")

    def test_rows_under_one_percent_are_one_line_and_json_keeps_them(self) -> None:
        root = make_fleet(names=("a", "b", "c"))
        self.job(1, "sdlc/epic/a", 60 * MB)
        report = fleet_disk.du(root)
        self.assertIn("and 3 more: ", "\n".join(report["report"]))  # b, c and shared
        self.assertFalse([r for r in report["report"] if r.startswith(("b ", "c ", "shared"))])
        self.assertEqual(sorted(report["agents"]), ["a", "b", "c"])

    def test_records_then_workspaces_and_shared_then_job_folders(self) -> None:
        root = make_fleet()
        self.job(1, "sdlc/epic/a", MB)
        self.job(4, "not ours", MB)
        self.record(5, MB, "their-project")
        real, order = os.scandir, []

        def opened(path):
            order.append(str(path))
            return real(path)

        with unittest.mock.patch.object(fleet_disk.os, "scandir", opened):
            fleet_disk.du(root)

        def last(part: str) -> int:
            return max(i for i, p in enumerate(order) if part in p)

        first_job = min(i for i, p in enumerate(order) if p.startswith(str(self.home / "jobs") + os.sep) and p.endswith("tmp"))
        self.assertLess(last(os.sep + "their-project" + os.sep), last(str(root / "a")))
        self.assertLess(last(str(root / "a")), first_job)

    def test_telemetry_off_walks_nothing_for_its_rows(self) -> None:
        root = make_fleet()
        with unittest.mock.patch.object(fleet_disk, "walk", side_effect=AssertionError("walked for no reader")):
            fleet_disk.log_usage(root)

    def test_tens_of_thousands_of_small_files_stay_quick(self) -> None:
        root = make_fleet()
        folder = self.job(1, "sdlc/epic/a", 1)
        for d in range(100):
            (folder / "tmp" / str(d)).mkdir()
            for f in range(300):
                os.close(os.open(folder / "tmp" / str(d) / str(f), os.O_CREAT | os.O_WRONLY))
        started = time.monotonic()
        report = fleet_disk.du(root)
        self.assertLess(time.monotonic() - started, 17)
        self.assertFalse(report["agents"]["a"]["at_least"])

    def test_nothing_under_the_real_claude_folder_is_opened(self) -> None:
        root = make_fleet()
        self.job(1, "sdlc/epic/a", MB)
        self.record(1, 10)
        opened: list = []

        def seen(real):
            def spy(path, *args, **kwargs):
                if not isinstance(path, int):
                    opened.append(os.path.realpath(path))
                return real(path, *args, **kwargs)
            return spy

        with unittest.mock.patch.object(os, "scandir", seen(os.scandir)), unittest.mock.patch("builtins.open", seen(builtins.open)), \
                unittest.mock.patch("io.open", seen(builtins.open)), disk(1):
            fleet_disk.du(root)
            fleet_disk.refusal(root)
            fleet_disk.warning(root)
        self.assertTrue(any(str(self.home) in p for p in opened))
        self.assertEqual([p for p in opened if p == REAL_CLAUDE or p.startswith(REAL_CLAUDE + os.sep)], [])


class Named(Claude):
    def test_the_refusal_names_the_three_largest_and_keeps_its_first_line(self) -> None:
        root = make_fleet()
        set_limits(root, {})
        self.job(1, "sdlc/epic/a", 30 * MB)
        self.record(2, 8 * MB, slug(clone_of(root, "b")))
        self.job(3, "not ours", 20 * MB)
        with disk(1):
            said = str(fleet_disk.refusal(root)).splitlines()
        self.assertIsNotNone(fleet_status_waits.FLOOR_REFUSAL.fullmatch(said[0]))
        self.assertIn("job folder of agent a: 30", said[1])
        self.assertIn("delete what it no longer needs", said[1])
        self.assertIn("not this fleet's", said[2])
        self.assertIn("session record of agent b: 16", said[3])
        self.assertNotIn("not ours", "\n".join(said))

    def test_the_early_warning_names_them_too(self) -> None:
        root = make_fleet()
        set_limits(root, {})
        self.job(1, "sdlc/epic/a", 30 * MB)
        with disk(25):
            self.assertIn("job folder of agent a", str(fleet_disk.warning(root)))

    def test_the_cap_counts_and_names_only_what_it_counted_before(self) -> None:
        root = make_fleet()
        self.job(1, "sdlc/epic/a", 30 * MB)
        set_limits(root, {"free_gb": 0, "disk_gb": 0.02})
        self.assertIsNone(fleet_disk.refusal(root))
        set_limits(root, {"free_gb": 0, "disk_gb": 0.0001})
        said = str(fleet_disk.refusal(root)).splitlines()
        self.assertIsNotNone(fleet_status_waits.CAP_REFUSAL.fullmatch(said[0]))
        self.assertNotIn("job folder", "\n".join(said))


class Told(Claude):
    """An agent whose job folder passes the limit hears it once."""

    def setUp(self) -> None:
        super().setUp()
        self.root = make_fleet()
        self.clock = [1_000_000.0]
        for target, value in (("HEAVY_BYTES", 5 * MB), ("now", lambda: self.clock[0])):
            patched = unittest.mock.patch.object(fleet_disk, target, value)
            patched.start()
            self.addCleanup(patched.stop)

    def look(self, later: float = 0) -> list:
        self.clock[0] += later
        fleet_disk.warning(self.root)
        return [m for m in bus.all_messages(self.root) if "job folder" in m["text"]]

    def test_told_once_and_again_only_after_it_fell_below_and_rose(self) -> None:
        folder = self.job(1, "sdlc/epic/a", 6 * MB)
        self.assertEqual([(m["to"], m.get("quiet")) for m in self.look()], [("a", True)])
        self.assertEqual(len(self.look(3600)), 1)
        (folder / "tmp" / "big").unlink()
        self.assertEqual(len(self.look(3600)), 1)
        fill(folder / "tmp" / "big", 6 * MB)
        self.assertEqual(len(self.look(3600)), 2)

    def test_it_looks_at_most_every_15_minutes(self) -> None:
        folder = self.job(1, "sdlc/epic/a", MB)
        self.assertEqual(self.look(), [])
        fill(folder / "tmp" / "more", 6 * MB)
        self.assertEqual(self.look(60), [])
        self.assertEqual(len(self.look(900)), 1)

    def test_a_done_agent_is_not_told(self) -> None:
        self.job(1, "sdlc/epic/a", 6 * MB)
        (clone_of(self.root, "a") / ".sdlc").mkdir(exist_ok=True)
        (clone_of(self.root, "a") / ".sdlc" / "context.md").write_text("**Status**: done\n")
        self.assertEqual(self.look(), [])

    def test_in_a_short_pass_every_folder_gets_a_turn_and_each_leads_in_its_pass(self) -> None:
        big = self.job(1, "sdlc/epic/a", 1)
        for d in range(100):
            fill(big / "tmp" / str(d) / "f", 1)
        self.job(2, "sdlc/epic/b", 6 * MB)
        spent, real = [0.0], os.scandir

        def opened(path):
            if str(path).startswith(str(self.home / "jobs") + os.sep):
                spent[0] += 0.1
            return real(path)

        with unittest.mock.patch.object(fleet_disk.os, "scandir", opened), unittest.mock.patch.object(fleet_disk, "clock", lambda: spent[0]):
            self.assertEqual([m["to"] for m in self.look()], ["b"])
        state = json.loads((self.root / "orchestrator" / "jobs.told.json").read_text())
        self.assertEqual(state["next"], "b")

class Release(Claude):
    """A finished agent gives its folder back."""

    def done(self, root: Path, name: str = "a", at: float = -60) -> Path:
        repo = clone_of(root, name)
        save_done(repo)
        when = time.time() + at
        os.utime(repo / ".sdlc" / "context.md", (when, when))
        return repo

    def reap(self, root: Path, *, run: bool = True) -> dict:
        with no_sessions():
            return fleet_reap.reap(root, run=run, finished=False)

    def test_an_announcement_to_everyone_after_done_keeps_nothing(self) -> None:
        root = make_fleet()
        repo = self.done(root)
        bus.send((root, "orchestrator"), "all", "base moved")
        self.assertEqual([r["agent"] for r in self.reap(root)["removed"]], ["a"])
        self.assertFalse(repo.exists())

    def test_a_message_by_name_or_an_earlier_announcement_keeps_the_folder(self) -> None:
        for to, at in (("a", -60), ("all", 30)):
            root = make_fleet()
            repo = self.done(root, at=at if to == "a" else -60)
            if to == "all":
                bus.send((root, "orchestrator"), "all", "before it was done")
                os.utime(repo / ".sdlc" / "context.md")
            else:
                bus.send((root, "orchestrator"), "a", "one question")
            why = self.reap(root)["kept"][0]["why"]
            self.assertIn("from orchestrator", why)
            self.assertIn("fleet.py wake a --run", why)
            self.assertTrue(repo.exists())

    def test_when_done_was_saved_is_in_doubt_the_folder_is_kept(self) -> None:
        root = make_fleet()
        repo = self.done(root, at=3600)  # a clock that went back
        bus.send((root, "orchestrator"), "all", "base moved")
        self.assertEqual(self.reap(root)["removed"], [])
        self.assertTrue(repo.exists())

    def test_an_agent_woken_a_moment_ago_keeps_its_folder(self) -> None:
        root = make_fleet()
        repo = self.done(root)
        bus.send((root, "orchestrator"), "all", "an announcement that wakes it")
        fleet_wakes.record(root, "a", ["unread:1"], "sent")  # this step's wake; the listing may not show the session yet
        self.assertEqual(self.reap(root)["removed"], [])
        self.assertTrue(repo.exists())
        with unittest.mock.patch.object(fleet_reap, "WOKEN_GRACE", 0):
            self.assertEqual([r["agent"] for r in self.reap(root)["removed"]], ["a"])

    def test_a_retired_agent_is_not_offered_a_wake_it_would_be_refused(self) -> None:
        root = make_fleet()
        self.done(root)
        (root / "orchestrator").mkdir(exist_ok=True)
        (root / "orchestrator" / "retired.json").write_text('["a"]')
        bus.send((root, "orchestrator"), "a", "thanks")
        why = self.reap(root)["kept"][0]["why"]
        self.assertNotIn("fleet.py wake", why)
        self.assertNotIn("--delete-clone", why)  # it would skip the archive and the record that keeps the agent done
        self.assertIn("is retired", why)

    def test_a_woken_agent_that_has_read_its_message_is_still_held(self) -> None:
        root = make_fleet()
        repo = self.done(root)
        bus.send((root, "orchestrator"), "a", "one question")
        fleet_wakes.record(root, "a", ["unread:1"], "sent")
        bus.inbox(root, "a")  # what its prompt hook does, at the start of the turn
        self.assertEqual(self.reap(root)["removed"], [])
        self.assertTrue(repo.exists())

    def test_the_kept_line_is_said_once_per_message(self) -> None:
        root = make_fleet()
        self.done(root)
        bus.send((root, "orchestrator"), "a", "one question")
        self.assertEqual(len(self.reap(root)["kept"]), 1)
        self.assertEqual(self.reap(root)["kept"], [])
        self.assertEqual(len(self.reap(root, run=False)["kept"]), 1, "a dry run always shows what is kept")
        told = [m for m in bus.pending(root, "orchestrator") if "one question" not in m["text"] and "wake a" in m["text"]]
        self.assertEqual([m.get("quiet", False) for m in told], [False])  # a quiet one would wake past the wake ledger
        bus.send((root, "orchestrator"), "a", "another")
        self.assertEqual(len(self.reap(root)["kept"]), 1)

    def test_a_retired_folder_with_no_saved_context_is_listed_with_its_size_and_stays(self) -> None:
        root = make_fleet()
        (root / "orchestrator").mkdir(exist_ok=True)
        (root / "orchestrator" / "retired.json").write_text('["a"]')
        report = self.reap(root)
        [row] = report["kept"]
        self.assertEqual(row["agent"], "a")
        self.assertIn("no saved context", row["why"])
        self.assertGreater(row["bytes"], 0)
        self.assertTrue(clone_of(root, "a").exists())


class EndOfLife(Claude):
    """Merged, /sdlc:pr done, retire, folder released, the branch kept in the store."""

    def merged_and_done(self, root: Path) -> Path:
        repo = clone_of(root, "a")
        (repo / "new.py").write_text("y")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "work")
        git(root.parent / "app", "pull", "-q", str(repo), "feat-a")  # the pull request merged
        git(repo, "fetch", "-q", "origin")
        save_done(repo)  # what /sdlc:pr done saves
        return repo

    def retires_itself(self, root: Path) -> None:
        with unittest.mock.patch.dict(os.environ, {"SDLC_AGENT_NAME": "a"}), contextlib.redirect_stdout(io.StringIO()), \
                unittest.mock.patch.object(fleet_lifecycle.subprocess, "Popen") as later, \
                fleetpatch.patch("of_agent", return_value="no process is read here"):  # every process starts through Popen
            self.assertEqual(fleet_lifecycle.retire(root, ["a", "--run"]), 0)
            self.assertEqual(self.released(root), [], "never its own folder")
        self.assertIn("claude stop", later.call_args[0][0][2])

    def test_a_self_retiring_session_keeps_its_folder_while_it_runs_and_the_branch_stays(self) -> None:
        root = make_fleet()
        repo = self.merged_and_done(root)
        row = {"name": "sdlc/epic/a", "sessionId": sid_of(1), "id": sid_of(1)[:8], "status": "busy", "pid": os.getpid()}
        with fleetpatch.patch("listed_sessions", return_value=[row]), fleetpatch.patch("listing_or_none", return_value=[row]):
            self.retires_itself(root)
            self.assertEqual(self.released(root), [], "still running")
        self.assertTrue(repo.exists())
        with no_sessions():
            self.assertEqual(self.released(root), ["a"])
        self.assertFalse(repo.exists())
        store = next((root / ".sdlc" / "repos").iterdir())
        self.assertIn("feat-a", git(store, "branch", "--list", "feat-a"))

    def released(self, root: Path) -> list:
        return [r["agent"] for r in fleet_reap.reap(root, run=True, finished=False)["removed"]]


class MigrateIsGone(Claude):
    def full_clones(self) -> Path:
        root = make_fleet(workspace="clone")
        path = root / ".sdlc" / "fleet.json"
        path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text()).items() if k != "workspace"}))
        return root

    def printed(self, root: Path, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), no_sessions(), \
                unittest.mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": str(root)}):
            code = fleet.main(list(argv))
        return code, out.getvalue()

    def test_the_verb_is_unknown(self) -> None:
        self.assertNotIn("migrate", fleet.VERBS)
        self.assertNotEqual(self.printed(self.full_clones(), "migrate", "--run")[0], 0)

    def test_a_fleet_of_full_clones_keeps_working(self) -> None:
        root = self.full_clones()
        save_done(clone_of(root, "a"))
        self.assertEqual(self.printed(root, "status")[0], 0)
        self.assertEqual(self.printed(root, "du")[0], 0)
        with no_sessions():
            self.assertEqual(fleet_reap.reap(root, run=True, finished=False)["removed"], [])
        self.assertEqual(self.printed(root, "retire", "a", "--run")[0], 0)
        self.assertTrue((clone_of(root, "a") / ".git").is_dir())
        self.assertIn("a", fleet.waves(root)["done"])

    def test_du_says_on_stderr_that_it_takes_a_while(self) -> None:
        root = make_fleet()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), no_sessions(), \
                unittest.mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": str(root)}):
            fleet.main(["du", "--json"])
        self.assertIn("may take a minute", err.getvalue())
        json.loads(out.getvalue())

    def test_du_prints_text_and_json_when_asked(self) -> None:
        root = make_fleet()
        code, text = self.printed(root, "du")
        self.assertEqual(code, 0)
        self.assertTrue(text.startswith("fleet epic: "), text)
        self.assertIn("job_bytes", json.loads(self.printed(root, "du", "--json")[1])["agents"]["a"])


if __name__ == "__main__":
    unittest.main()
