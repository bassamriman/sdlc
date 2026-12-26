"""One timing row per hook process, monthly files packed without losing or double-counting a row, and reflect comparing commits by CPU time."""
from __future__ import annotations

import contextlib
import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import hooktime
import record
import reflect
import targets

NOW = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
LONG_AGO = time.time() - 3 * 86400


def row(ts: str, **fields) -> str:
    return json.dumps({"ts": ts, "kind": "hook", "hook": "guard", "ms": 1.0, **fields}) + "\n"


def rows_under(folder: Path) -> list[dict]:
    return [json.loads(line) for path in sorted(folder.glob("hooks-????-??.jsonl")) for line in path.read_text().splitlines()]


class DataCase(unittest.TestCase):
    def setUp(self) -> None:
        self.data = Path(tempfile.mkdtemp())
        self.cwd = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.data, True)
        self.addCleanup(shutil.rmtree, self.cwd, True)
        clean = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}
        self.env = {**clean, "SDLC_DATA_DIR": str(self.data)}
        (self.data / "telemetry.on").touch()

    def script(self, name: str, *args: str, stdin: str = "", **env: str):
        return subprocess.run([sys.executable, str(SCRIPTS / name), *args], cwd=self.cwd, input=stdin, capture_output=True, text=True,
                              env={**self.env, **env}, check=False)

    def event(self, **fields) -> str:
        return json.dumps({"cwd": str(self.cwd), "session_id": "s1", **fields})

    def bash(self, command: str) -> str:
        return self.event(tool_name="Bash", tool_input={"command": command})

    def old(self, name: str, *lines: str, mtime: float = LONG_AGO) -> Path:
        path = self.data / name
        path.write_text("".join(lines))
        os.utime(path, (mtime, mtime))
        return path


class OneRowTests(DataCase):
    def test_a_dispatch_process_writes_one_row_for_all_its_checks(self) -> None:
        self.script("dispatch.py", "PreToolUse", stdin=self.bash("echo very-secret-word"))
        [found] = rows_under(self.data)
        self.assertEqual({k: found[k] for k in ("kind", "event", "tool", "sid")}, {"kind": "hook", "event": "PreToolUse", "tool": "Bash", "sid": "s1"})
        self.assertEqual(sorted(found["checks"]), ["guard", "isolate"])
        self.assertTrue(found["ms"] > 0 and found["cpu"] > 0 and len(found["checks"]["guard"]) == 2)
        self.assertEqual(sorted(found), sorted(["ts", "sha", "kind", "event", "tool", "sid", "ms", "cpu", "checks"]))
        self.assertNotIn("very-secret-word", json.dumps(found))

    def test_the_compaction_reviewer_and_stop_hooks_each_write_one(self) -> None:
        self.script("precompact.py", stdin=self.event(hook_event_name="PreCompact"))
        self.script("reviewrec.py", stdin=self.event(agent_type="Explore"))
        self.script("stopgate.py", stdin=self.event(hook_event_name="Stop"))
        self.assertEqual([(r["event"], r["sid"]) for r in rows_under(self.data)], [("PreCompact", "s1"), ("SubagentStop", "s1"), ("Stop", "s1")])

    def test_no_row_and_no_file_when_telemetry_is_off(self) -> None:
        (self.data / "telemetry.on").unlink()
        self.script("dispatch.py", "PreToolUse", stdin=self.bash("ls"))
        self.script("stopgate.py", stdin=self.event())
        self.assertEqual(list(self.data.iterdir()), [])


@unittest.skipIf(os.geteuid() == 0, "root writes into a read-only folder")
class UnwritableLogTests(DataCase):
    def run_both(self, script: str, *args: str, stdin: str) -> tuple:
        writable = self.script(script, *args, stdin=stdin)
        for path in self.data.glob("hooks-*"):
            path.unlink()
        self.data.chmod(0o500)
        self.addCleanup(self.data.chmod, 0o700)
        locked = self.script(script, *args, stdin=stdin)
        self.data.chmod(0o700)
        return ((writable.returncode, writable.stdout, writable.stderr), (locked.returncode, locked.stdout, locked.stderr))

    def test_an_allow_a_refusal_and_an_ask_are_the_same(self) -> None:
        for command in ("ls", "git push origin x"):
            writable, locked = self.run_both("dispatch.py", "PreToolUse", stdin=self.bash(command))
            self.assertEqual(locked, writable)
            self.assertEqual('"ask"' in locked[1], command != "ls", locked)
        writable, locked = self.run_both("dispatch.py", "PreToolUse", stdin="{bad")
        self.assertEqual(locked, writable)
        self.assertEqual(locked[0], 2)

    def test_the_other_hooks_stay_silent(self) -> None:
        for script in ("stopgate.py", "precompact.py", "reviewrec.py"):
            writable, locked = self.run_both(script, stdin=self.event())
            self.assertEqual(locked, writable)


class PackTests(DataCase):
    def setUp(self) -> None:
        super().setUp()
        roomy = unittest.mock.patch.object(shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(10 ** 12, 0, 10 ** 12))
        roomy.start()
        self.addCleanup(roomy.stop)

    def test_the_packer_runs_as_a_program(self) -> None:
        source = self.old("hooks.jsonl", row("2020-01-05T00:00:00+00:00"))
        done = self.script("hooktime.py", "pack")
        self.assertEqual((done.returncode, done.stderr, source.exists(), sorted(self.packed())), (0, "", False, ["hooks-2020-01"]))

    def test_a_file_that_fails_does_not_stop_the_next_and_leaves_no_open_writer(self) -> None:
        bad = self.old("hooks-2020-01.jsonl", row("2020-01-05T00:00:00+00:00"))
        good = self.old("hooks-2020-02.jsonl", row("2020-02-05T00:00:00+00:00"))
        real = hooktime.read_back
        with unittest.mock.patch.object(hooktime, "read_back", lambda paths: 1 / 0 if "2020-01" in paths[0].name else real(paths)):
            hooktime.pack(self.data)
        self.assertEqual((bad.exists(), good.exists()), (True, False))

    def test_the_packer_is_started_at_most_once_an_hour(self) -> None:
        self.assertEqual((self.started_by("Stop"), self.started_by("Stop")), (1, 0))
        os.utime(self.data / "hooks.pack.lock", (LONG_AGO, LONG_AGO))
        self.assertEqual(self.started_by("Stop"), 1)

    def packed(self) -> dict:
        return {p.name.split(".")[0]: gzip.decompress(p.read_bytes()).decode() for p in self.data.glob("hooks-*.jsonl.gz")}

    def test_a_finished_month_is_compressed_and_keeps_every_byte(self) -> None:
        lines = [row("2020-01-05T00:00:00+00:00"), "not json\n", row("2020-01-06T00:00:00+00:00")]
        source = self.old("hooks-2020-01.jsonl", *lines)
        hooktime.pack(self.data)
        self.assertFalse(source.exists())
        self.assertEqual(sorted("".join(self.packed().values()).splitlines(True)), sorted(lines))

    def test_the_old_log_is_split_by_month(self) -> None:
        first, second = row("2020-01-05T00:00:00+00:00"), row("2020-02-05T00:00:00+00:00")
        source = self.old("hooks.jsonl", first, second)
        hooktime.pack(self.data)
        self.assertFalse(source.exists())
        self.assertEqual(self.packed(), {"hooks-2020-01": first, "hooks-2020-02": second})

    def test_a_log_written_within_a_day_or_of_this_month_is_left(self) -> None:
        recent = self.old("hooks.jsonl", row("2020-01-05T00:00:00+00:00"), mtime=time.time() - 3600)
        current = self.old(f"hooks-{NOW[:7]}.jsonl", row(NOW))
        hooktime.pack(self.data)
        self.assertTrue(recent.exists() and current.exists())
        self.assertEqual(self.packed(), {})

    def test_a_row_appended_while_packing_keeps_the_plain_file(self) -> None:
        source = self.old("hooks.jsonl", row("2020-01-05T00:00:00+00:00"))
        real = hooktime.read_back

        def append_first(paths):
            with source.open("a") as handle:
                handle.write(row("2020-01-06T00:00:00+00:00"))
            return real(paths)

        with unittest.mock.patch.object(hooktime, "read_back", append_first):
            hooktime.pack(self.data)
        self.assertEqual(len(source.read_text().splitlines()), 2)
        self.assertEqual(len(list(hooktime.lines(self.data))), 2)

    def test_a_copy_that_reads_back_short_keeps_the_plain_file(self) -> None:
        source = self.old("hooks.jsonl", row("2020-01-05T00:00:00+00:00"))
        with unittest.mock.patch.object(hooktime, "read_back", lambda paths: (0, 0)):
            hooktime.pack(self.data)
        self.assertTrue(source.exists())

    def test_a_crash_at_any_point_leaves_one_complete_copy_counted_once(self) -> None:
        lines = [row("2020-01-05T00:00:00+00:00"), row("2020-02-05T00:00:00+00:00")]
        real = os.replace
        for renames_before_the_crash in (0, 1, 2):
            for path in self.data.glob("hooks*"):
                path.unlink()
            source = self.old("hooks.jsonl", *lines)
            done: list = []

            def crash(*args, done=done, renames_before_the_crash=renames_before_the_crash):
                if len(done) == renames_before_the_crash:
                    raise KeyboardInterrupt
                done.append(real(*args))

            def crash_at_the_end(paths):
                raise KeyboardInterrupt

            with unittest.mock.patch.object(os, "replace", crash), unittest.mock.patch.object(hooktime, "read_back", crash_at_the_end), \
                    contextlib.suppress(KeyboardInterrupt):
                hooktime.pack(self.data)
            self.assertTrue(source.exists())
            self.assertEqual(sorted(hooktime.lines(self.data)), lines, renames_before_the_crash)
            os.utime(source, (LONG_AGO, LONG_AGO))
            hooktime.pack(self.data)
            self.assertEqual(sorted(hooktime.lines(self.data)), lines)
            self.assertFalse(source.exists())

    def test_nothing_is_packed_or_started_below_a_gigabyte_of_free_disk(self) -> None:
        source = self.old("hooks.jsonl", row("2020-01-05T00:00:00+00:00"))
        full = shutil._ntuple_diskusage(10 ** 12, 10 ** 12, 10 ** 8)
        with unittest.mock.patch.object(shutil, "disk_usage", lambda path: full):
            self.assertFalse(hooktime.packable(self.data))
            hooktime.pack(self.data)
        self.assertTrue(source.exists())

    def test_only_one_packer_runs(self) -> None:
        source = self.old("hooks.jsonl", row("2020-01-05T00:00:00+00:00"))
        with hooktime.only_one(self.data) as mine, hooktime.only_one(self.data) as second:
            self.assertEqual((mine, second), (True, False))
            hooktime.pack(self.data)
        self.assertTrue(source.exists())

    def started_by(self, event: str) -> int:
        self.old("hooks.jsonl", row("2020-01-05T00:00:00+00:00"))
        with unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": str(self.data)}), unittest.mock.patch.object(subprocess, "Popen") as popen:
            hooktime.write_row(event, "Bash", "s1", 1.0, {})
        return popen.call_count

    def test_a_gate_never_starts_the_packer_and_another_hook_does(self) -> None:
        self.assertEqual((self.started_by("PreToolUse"), self.started_by(""), self.started_by("PostToolUse")), (0, 0, 1))


class ReadTests(DataCase):
    def reflect(self) -> dict:
        return json.loads(self.script("reflect.py").stdout)["hook_latency"]["hooks"]

    def new_row(self, sha: str, cpu: float, ms: float = 100.0) -> str:
        return json.dumps({"ts": NOW, "sha": sha, "kind": "hook", "event": "PreToolUse", "tool": "Bash", "sid": "s",
                           "ms": ms, "cpu": cpu, "checks": {"guard": [ms, cpu]}}) + "\n"

    def test_two_commits_are_compared_by_median_cpu_time(self) -> None:
        (self.data / f"hooks-{NOW[:7]}.jsonl").write_text(
            "".join([self.new_row("a", 20, ms=900)] * 5 + [self.new_row("b", 30, ms=10)] * 4 + [self.new_row("b", 500, ms=10)]))
        hooks = self.reflect()
        self.assertEqual(hooks["guard"], {"count": 5, "p95_ms": 10, "max_ms": 10, "over_budget": False, "cpu_ms": 30, "previous_cpu_ms": 20,
                                          "regressed": True, "commit": "b", "previous_commit": "a"})
        self.assertEqual(hooks["PreToolUse Bash"]["previous_cpu_ms"], 20)

    def test_old_rows_are_still_read(self) -> None:
        (self.data / "hooks.jsonl").write_text(row(NOW, v="1.0"))
        self.assertEqual(self.reflect()["guard"], {"count": 1, "p95_ms": 1.0, "max_ms": 1.0, "over_budget": False, "cpu_ms": None, "previous_cpu_ms": None,
                                                  "regressed": False, "commit": "1.0", "previous_commit": None})

    def regressed(self, *rows: str) -> bool:
        (self.data / f"hooks-{NOW[:7]}.jsonl").write_text("".join(rows))
        return self.reflect()["guard"]["regressed"]

    def test_one_slow_call_shows_in_the_longest_wall_time(self) -> None:
        (self.data / f"hooks-{NOW[:7]}.jsonl").write_text("".join([self.new_row("a", 20, ms=10)] * 99 + [self.new_row("a", 20, ms=9000)]))
        self.assertEqual((self.reflect()["guard"]["p95_ms"], self.reflect()["guard"]["max_ms"]), (10, 9000))

    def test_a_few_calls_are_no_regression(self) -> None:
        self.assertFalse(self.regressed(*[self.new_row("a", 10)] * 50, *[self.new_row("b", 40)] * 4))
        self.assertFalse(self.regressed(*[self.new_row("a", 10)] * 4, *[self.new_row("b", 40)] * 50))

    def test_a_commit_with_few_calls_does_not_hide_a_regression(self) -> None:
        self.assertTrue(self.regressed(*[self.new_row("a", 10)] * 50, *[self.new_row("b", 10)] * 2, *[self.new_row("c", 40)] * 50))
        self.assertEqual(self.reflect()["guard"]["previous_commit"], "a")

    def test_a_rise_below_the_floor_is_no_regression(self) -> None:
        self.assertFalse(self.regressed(*[self.new_row("a", 2)] * 5, *[self.new_row("b", 4)] * 5))

    def test_a_copy_without_a_commit_is_told_apart_by_its_version(self) -> None:
        with unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": str(self.data)}), unittest.mock.patch.object(record, "commit_of", lambda root: None):
            hooktime.write_row("Stop", "", "s", 1.0, {})
        [found] = rows_under(self.data)
        self.assertEqual((found["v"], "sha" in found), (record.version(), False))

    def test_only_the_months_in_the_window_are_read(self) -> None:
        stray = row(NOW)
        (self.data / "hooks-2020-01.jsonl").write_text(stray)
        with gzip.open(self.data / "hooks-2020-02.abc.jsonl.gz", "wt") as handle:
            handle.write(stray)
        (self.data / f"hooks-{NOW[:7]}.jsonl").write_text(stray)
        with unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": str(self.data)}):
            self.assertEqual(len(reflect.read("hooks", 7)), 1)
            self.assertEqual(len(reflect.read("hooks")), 3)

    def test_a_torn_packed_file_does_not_stop_the_report(self) -> None:
        (self.data / f"hooks-{NOW[:7]}.abc.jsonl.gz").write_bytes(gzip.compress(row(NOW).encode())[:-9])
        (self.data / f"hooks-{NOW[:7]}.jsonl").write_text(row(NOW))
        self.assertGreaterEqual(self.reflect()["guard"]["count"], 1)


LOADED = """
import contextlib, json, runpy, sys
sys.path.insert(0, {scripts!r})
with contextlib.suppress(SystemExit):
    {run}
print(json.dumps(sorted(sys.modules)), file=sys.stderr)
"""


class StartUpTests(DataCase):
    def setUp(self) -> None:
        super().setUp()
        (self.data / "telemetry.on").unlink()

    def loaded(self, run: str, stdin: str = "{}", **env: str) -> tuple[set, str]:
        done = subprocess.run([sys.executable, "-c", LOADED.format(scripts=str(SCRIPTS), run=run)], cwd=self.cwd, input=stdin,
                              capture_output=True, text=True, env={**self.env, **env}, check=True)
        return set(json.loads(done.stderr.splitlines()[-1])), done.stdout

    def stop(self, **env: str) -> tuple[set, str]:
        return self.loaded(f"runpy.run_path({str(SCRIPTS / 'stopgate.py')!r}, run_name='__main__')", **env)

    def test_the_stop_hook_loads_nothing_without_work(self) -> None:
        modules, said = self.stop()
        self.assertEqual((modules & {"bus", "fleet", "fleet_core", "fleet_state", "subprocess"}, said), (set(), ""))

    def test_a_workspace_outside_a_fleet_still_gets_its_plan_reminder(self) -> None:
        (self.cwd / ".sdlc").mkdir()
        (self.cwd / ".sdlc" / "plan.md").write_text("- [ ] slice")
        (self.cwd / ".sdlc" / "context.md").write_text("**Status**: in-progress\n")
        subprocess.run(["git", "init", "-q"], cwd=self.cwd, check=True)
        modules, said = self.stop(SDLC_AGENT_WORKSPACE=str(self.cwd))
        self.assertEqual(json.loads(said)["decision"], "block")
        self.assertNotIn("fleet", modules)

    def test_prlink_loads_the_guard_only_for_a_pr_command(self) -> None:
        run = "import prlink; prlink.main()"
        modules, _ = self.loaded(run, stdin=self.bash("ls -la"))
        self.assertEqual(modules & {"guard", "notify", "record", "state", "subprocess"}, set())
        modules, _ = self.loaded(run, stdin=self.bash("gh pr create --fill"))
        self.assertIn("guard", modules)

    def test_isolate_loads_no_notifier_for_a_call_it_lets_through(self) -> None:
        modules, _ = self.loaded("import isolate; isolate.main()", stdin=self.bash("ls"))
        self.assertEqual(modules & {"notify", "bus", "state", "subprocess", "hashlib"}, set())

    def broken(self, module: str, failure: str = "raise ImportError") -> Path:
        copy = self.cwd / "plugin" / "scripts"
        shutil.copytree(SCRIPTS, copy, ignore=shutil.ignore_patterns("__pycache__"))
        (copy / f"{module}.py").write_text(f"{failure}('broken on purpose')\n")
        return copy

    def test_a_stop_hook_that_cannot_import_says_so(self) -> None:
        """The session sees a failed Stop hook with the traceback: exit 1 and no decision, so the turn ends and nothing is hidden."""
        for module, failure in (("bus", "raise ImportError"), ("fleet_core", "raise ImportError"), ("fleet_core", "raise TypeError")):
            copy = self.broken(module, failure)
            env = {**self.env, "SDLC_FLEET_ROOT": str(self.cwd), "SDLC_AGENT_NAME": "a", "SDLC_AGENT_WORKSPACE": str(self.cwd)}
            done = subprocess.run([sys.executable, str(copy / "stopgate.py")], input="{}", capture_output=True, text=True, env=env, check=False)
            self.assertEqual((done.returncode, done.stdout), (1, ""), module)
            self.assertIn("broken on purpose", done.stderr)
            shutil.rmtree(copy)

    def test_a_refusal_that_needs_the_notifier_refuses_when_it_cannot_load(self) -> None:
        copy = self.broken("notify")
        env = {**self.env, "SDLC_AGENT_WORKSPACE": str(self.cwd), "SDLC_GATES": "message=ask"}
        event = self.event(tool_name="SendMessage", tool_input={"to": "other", "message": "x"}, permission_mode="bypassPermissions")
        done = subprocess.run([sys.executable, str(copy / "dispatch.py"), "PreToolUse"], input=event, capture_output=True, text=True, env=env,
                              check=False)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("broken on purpose", done.stderr)


class AliasTests(DataCase):
    def test_every_listed_word_is_a_git_builtin(self) -> None:
        out = subprocess.run(["git", "--list-cmds=builtins"], capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(targets.BUILTINS - set(out), set())

    def test_a_builtin_is_not_looked_up_and_push_still_counts(self) -> None:
        with unittest.mock.patch.object(targets, "read", side_effect=AssertionError("looked up")):
            self.assertEqual([targets.pushes_as(w, ".") for w in ("status", "diff", "commit", "push", "send-pack")], [False] * 3 + [True] * 2)

    def test_an_alias_is_still_followed(self) -> None:
        with unittest.mock.patch.object(targets, "read", side_effect=["ship", "push origin"]):
            self.assertTrue(targets.pushes_as("up", "."))

    def test_a_lookup_that_times_out_raises(self) -> None:
        def late(*args, **kwargs):
            raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

        with unittest.mock.patch.object(subprocess, "run", late), self.assertRaises(subprocess.TimeoutExpired):
            targets.read(str(self.cwd), "config", "--get", "alias.up")


if __name__ == "__main__":
    unittest.main()
