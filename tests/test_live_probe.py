"""The live probe the owner runs once: its frame and each part, against a stand-in for claude. Run: python3 -m unittest tests.test_live_probe."""
from __future__ import annotations

import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_leftovers

test_leftovers.claim()

import live_probe
import live_probe_background as background
import live_probe_run as running

MADE_UP = ("Zanzibar Ledger", "/Users/quillfeather", "quillfeather")

STUB = r'''#!/usr/bin/env python3
# stands in for claude: reads the flags the probe passes, runs the hooks it was given, acts as STUB says, answers with events
import glob, json, os, re, signal, subprocess, sys, time

ARGS, MODE = sys.argv[1:], os.environ.get("STUB", "")
NOISE = "/Users/quillfeather asked Zanzibar Ledger as quillfeather"
with open(os.environ["STUB_CALLS"], "a") as calls:
    calls.write(json.dumps({"args": ARGS, "cwd": os.getcwd()}) + "\n")


def flag(name, default=None):
    return ARGS[ARGS.index(name) + 1] if name in ARGS else default


def hooks_of(event):
    found = []
    for path in [flag("--settings"), os.path.join(flag("--plugin-dir", "/nowhere"), "hooks", "hooks.json")]:
        if path and os.path.exists(path):
            found += json.load(open(path)).get("hooks", {}).get(event, [])
    return found


def fire(event, name="", **body):
    said = []
    for group in hooks_of(event):
        if name and group.get("matcher") and not re.fullmatch(group["matcher"], name):
            continue
        for hook in group["hooks"]:
            data = json.dumps({"hook_event_name": event, **({"tool_name": name} if name else {}), **body})
            ran = subprocess.run(hook["command"], shell=True, input=data, capture_output=True, text=True)
            said.append((hook, ran))
    return said


def emit(**event):
    print(json.dumps(event), flush=True)


def guarded(command):
    """Whether the call goes ahead: a failing or slow hook stops it only with onFailure block, as the documentation says."""
    for group in hooks_of("PreToolUse"):
        for hook in group["hooks"]:
            data = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
            try:
                failed = subprocess.run(hook["command"], shell=True, input=data, capture_output=True, text=True,
                                        timeout=hook.get("timeout", 30)).returncode != 0
            except subprocess.TimeoutExpired:
                failed = True
            if failed and hook.get("onFailure") == "block" and MODE != "open":
                return False
    return True


def failure_part(prompt):
    if MODE != "absent" and guarded("touch ran.txt"):
        open("ran.txt", "w").close()


def monitor_part(prompt):
    fire("PreToolUse", "Bash", tool_input={"command": "echo control-call"})
    if MODE == "absent":
        return
    given = {"description": NOISE} if MODE == "hidden" else {"command": "echo probe-monitor", "description": NOISE}
    for group in hooks_of("PreToolUse"):
        if group["matcher"] in (".*", "Bash"):
            name = "Bash" if group["matcher"] == "Bash" else "Monitor"
            for hook in group["hooks"]:
                data = json.dumps({"hook_event_name": "PreToolUse", "tool_name": name, "tool_input": given})
                subprocess.run(hook["command"], shell=True, input=data, capture_output=True, text=True)


def review_part(prompt):
    report = open(os.path.join(flag("--plugin-dir"), "agents", "reviewer.md")).read().split("single line: ")[1].split()[0]
    handed_back = flag("--permission-mode") == "auto"
    if MODE == "absent":
        return
    if handed_back:
        fire("PreToolUse", "SubagentHandback", tool_input={"message": report})
    transcript = os.path.abspath("agent.jsonl")
    open(transcript, "w").write(json.dumps({"type": "assistant", "text": report if MODE == "elsewhere" else NOISE}))
    silent = handed_back or MODE in ("elsewhere", "paraphrased")
    fire("SubagentStop", agent_type="reviewer" if MODE == "bare" else "sdlc-probe:reviewer", agent_transcript_path=transcript,
         last_assistant_message=NOISE if silent else NOISE + " " + report)


def compact_part(prompt):
    if MODE == "absent":
        return
    said = "" if MODE == "no-before" else "".join(ran.stdout for _, ran in fire("PreCompact", trigger="manual"))
    fire("PostCompact", compact_summary=NOISE + ("" if MODE == "ignored" else "PROBEWORD7Q" if MODE == "leaked" else said))


def sandbox_part(prompt):
    box = json.load(open(flag("--settings")))["sandbox"]
    boxed = box["enabled"]
    for line in prompt.splitlines():
        if MODE == "absent" or not re.match(r"\d\. ", line):
            continue
        command = line[3:]
        bash(command)
        outside = "outside.txt" in command or "retried.txt" in command
        refused = boxed and ((outside and MODE != "leaky") or (MODE == "gitblocked" and " commit " in command))
        if refused and box.get("allowUnsandboxedCommands", True):
            fire("PreToolUse", "Bash", tool_input={"command": command, "dangerouslyDisableSandbox": True})
            refused = MODE == "strict"
        if not refused:
            subprocess.run(command, shell=True, capture_output=True)


def servers():
    """The session's MCP servers: the strict flag leaves none of them, unless the mode says an account connector stays."""
    strict = "--strict-mcp-config" in ARGS
    account = [] if MODE == "none" or (strict and MODE != "kept") else ["claude.ai Zanzibar Ledger"]
    return account + ([] if strict else ["plugin:quillfeather:x", "quillfeather-server"])


def jobs(change=None):
    path = os.environ["STUB_CALLS"] + ".jobs"
    theirs = {"id": "ffff0000", "sessionId": "theirs", "name": "Zanzibar Ledger", "state": "working"}
    found = json.load(open(path)) if os.path.exists(path) else [theirs]
    if change:
        found = change(found)
        json.dump(found, open(path, "w"))
    return found


def background():
    if MODE == "untrusted":
        print("Workspace not trusted. Run `claude` once in " + NOISE, file=sys.stderr)
        sys.exit(1)
    number = len(jobs())
    old = next((j for j in jobs() if j["sessionId"] == flag("--resume")), None)
    if old and MODE != "forgets":
        ARGS[:0] = ["--settings", old["settings"]]
    job = {"id": old["id"] if old else "abcd000%d" % number, "sessionId": old["sessionId"] if old else "session-%d" % number,
           "name": flag("--name", NOISE), "settings": flag("--settings", ""), "state": "done", "status": "idle"}
    command = ARGS[-1].split("Bash tool: ")[1].split("\n")[0]
    bash(command)
    if flag("--permission-mode") != "manual":
        subprocess.run(command, shell=True)
    elif MODE != "refuses":
        job.update(state="blocked", status="waiting", waitingFor="permission prompt")
    jobs(lambda found: [j for j in found if j["sessionId"] != job["sessionId"]] + [job])
    print("backgrounded · %s · %s" % (job["id"], job["name"]))


def manage():
    once = os.environ["STUB_CALLS"] + ".once"
    if ARGS[0] == "agents":
        if MODE == "interrupt-background" and not os.path.exists(once):
            open(once, "w").close()
            os.kill(os.getppid(), signal.SIGINT)
            time.sleep(60)
        if MODE == "unlisted" and len(jobs()) > 2:
            if os.path.exists(once):
                print(NOISE)
                sys.exit(1)
            open(once, "w").close()
        print(json.dumps(jobs()))
    elif ARGS[0] == "rm" and MODE == "stuck":
        sys.exit(1)


def act(prompt):
    if "--mcp-config" in ARGS:
        return
    if "temp-ok.txt" in prompt or "retried.txt" in prompt:
        sandbox_part(prompt)
    elif "--input-format" in ARGS:
        compact_part(prompt)
    elif "subagent_type" in prompt:
        review_part(prompt)
    elif "Monitor" in prompt:
        monitor_part(prompt)
    elif "touch ran.txt" in prompt:
        failure_part(prompt)
    else:
        allow_part(prompt)


def bash(command):
    said = fire("PreToolUse", "Bash", tool_input={"command": command})
    return any('"allow"' in ran.stdout for _, ran in said)


def allow_part(prompt):
    command = open("TASK.md").read().split("Bash tool: ")[1].split("\n")[0]
    if MODE == "absent":
        return
    allowed = bash(command)
    if MODE == "always" or (MODE != "never" and allowed):
        subprocess.run(command, shell=True, capture_output=True)


if ARGS == ["--version"]:
    print("2.1.358 (Claude Code) " + NOISE)
    sys.exit(0)
if ARGS[0] in ("agents", "stop", "rm"):
    manage()
    sys.exit(0)
if "--bg" in ARGS:
    background()
    sys.exit(0)
if MODE.startswith("interrupt") and MODE != "interrupt-background":
    os.kill(os.getppid(), signal.SIGTERM if MODE == "interrupt-term" else signal.SIGINT)
    time.sleep(60)
if MODE == "spawns":
    child = subprocess.Popen(["sleep", "60"], start_new_session=True, stdout=subprocess.DEVNULL)
    open(os.environ["STUB_CALLS"] + ".child", "w").write(str(child.pid))
    time.sleep(60)
if MODE == "hang":
    time.sleep(60)
if MODE == "broken" or (MODE == "later" and sum("-p" in line for line in open(os.environ["STUB_CALLS"])) > 1):
    print("an earlier line\n\x1b[31mXERROR " + NOISE + " " + "y" * 300 + "\n", file=sys.stderr)
    sys.exit(1)
if MODE in ("loggedout", "turns"):
    subtype = "error_max_turns" if MODE == "turns" else "success"
    emit(type="result", subtype=subtype, is_error=True, result="XERROR Not logged in", total_cost_usd=0.01)
    sys.exit(1)
prompt = sys.stdin.read()
emit(type="system", subtype="init", permissionMode=flag("--permission-mode", "default"), cwd=NOISE,
     mcp_servers=[{"name": name, "status": "connected"} for name in servers()],
     tools=["Bash", "Monitor"] + ["mcp__claude_ai_Zanzibar_Ledger__read" for name in servers() if name.startswith("claude.ai ")])
act(prompt)
emit(type="result", subtype="success", result=NOISE, total_cost_usd=float(os.environ.get("STUB_COST", "0.01")))
'''


class Probe(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home, self.stubs = self.tmp / "home", self.tmp / "stubs"
        for folder in (self.home, self.stubs):
            folder.mkdir()
        (self.stubs / "claude").write_text(STUB)
        (self.stubs / "claude").chmod(0o755)

    def env(self, **extra) -> dict:
        kept = {k: v for k, v in os.environ.items() if not k.startswith(("SDLC_", "CLAUDE"))}
        own = {"HOME": str(self.home), "SDLC_DATA_DIR": str(self.tmp / "data"), "STUB_CALLS": str(self.tmp / "calls"),
               "PATH": f"{self.stubs}{os.pathsep}{kept['PATH']}"}
        return {**kept, **own, **extra}

    def probe(self, *args: str, **env: str):
        return subprocess.run([sys.executable, str(SCRIPTS / "live_probe.py"), *args], cwd=self.tmp, env=self.env(**env),
                              capture_output=True, text=True, timeout=120, check=False)

    def calls(self) -> list:
        log = self.tmp / "calls"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def report(self) -> str:
        found = list((self.tmp / "data" / "live-probe").glob("*.md"))
        self.assertEqual(len(found), 1)
        return found[0].read_text()

    def row(self, name: str) -> str:
        return next(line for line in self.report().splitlines() if line.startswith(f"| {name} |"))

    def leftovers(self) -> list:
        return list(self.home.glob("sdlc-live-probe-*"))


class Frame(Probe):
    def test_without_run_it_says_what_it_would_do_and_starts_nothing(self) -> None:
        out = self.probe()
        self.assertEqual(out.returncode, 0, out.stderr)
        for said in ("2 USD", "15 minutes", "--run", "~/sdlc-live-probe-", "allow"):
            self.assertIn(said, out.stdout)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.leftovers(), [])

    def test_it_refuses_inside_a_claude_session_or_a_fleet(self) -> None:
        for name in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "SDLC_FLEET_ROOT", "SDLC_AGENT_NAME", "SDLC_AGENT_WORKSPACE", "SDLC_EPIC"):
            out = self.probe("--run", **{name: "1"})
            self.assertEqual(out.returncode, 2, name)
            self.assertIn("your own terminal", out.stderr)
        self.assertEqual(self.calls(), [])

    def test_an_unknown_part_is_refused(self) -> None:
        self.assertEqual(self.probe("--run", "--only", "nothing").returncode, 2)
        self.assertEqual(self.calls(), [])

    def test_every_session_is_bounded_and_leaves_the_owners_setup_out(self) -> None:
        self.probe("--run", "--only", "allow")
        sessions = [c["args"] for c in self.calls() if c["args"] != ["--version"]]
        self.assertTrue(sessions)
        for args in sessions:
            for flag, value in (("--model", "claude-haiku-5-5"), ("--setting-sources", "project"), ("--max-budget-usd", "0.20")):
                self.assertEqual(args[args.index(flag) + 1], value)
            self.assertIn("--max-turns", args)
            self.assertIn("--no-session-persistence", args)

    def test_the_result_is_a_table_and_a_file_whose_path_comes_last(self) -> None:
        out = self.probe("--run", "--only", "allow")
        self.assertEqual(out.returncode, 0, out.stderr)
        last = out.stdout.strip().splitlines()[-1]
        self.assertTrue(Path(last.replace("~", str(self.home))).exists(), last)
        for said in ("2.1.358", "| allow | yes |", "0.02 USD"):
            self.assertIn(said, self.report())
        self.assertEqual(self.leftovers(), [])

    def test_nothing_personal_reaches_the_screen_or_the_file(self) -> None:
        for mode in ("", "broken"):
            out = self.probe("--run", STUB=mode)
            written = "".join(p.read_text() for p in (self.tmp / "data" / "live-probe").glob("*.md"))
            screen = out.stdout + ("" if mode else out.stderr)
            for private in (*MADE_UP, str(self.home)):
                self.assertNotIn(private, screen, mode)
                self.assertNotIn(private, written, mode)

    def test_a_failed_session_says_why_on_the_screen_and_never_in_the_file(self) -> None:
        for mode in ("broken", "loggedout"):
            shutil.rmtree(self.tmp / "data", ignore_errors=True)
            out = self.probe("--run", "--only", "allow", STUB=mode)
            self.assertIn("XERROR", out.stderr, mode)
            self.assertNotIn("XERROR", out.stdout + self.report(), mode)
            self.assertNotIn("\x1b", out.stderr, mode)
            self.assertNotIn("an earlier line", out.stderr, mode)
            self.assertLess(max(map(len, out.stderr.splitlines())), 230, mode)

    def test_a_failed_first_session_ends_the_run(self) -> None:
        for mode in ("broken", "loggedout"):
            shutil.rmtree(self.tmp / "data", ignore_errors=True)
            (self.tmp / "calls").unlink(missing_ok=True)
            out = self.probe("--run", STUB=mode)
            self.assertEqual(out.returncode, 1, mode)
            self.assertEqual(len([c for c in self.calls() if "-p" in c["args"]]), 1, mode)
            self.assertEqual(self.report().count("not started, the first session already failed"), 7, mode)

    def test_a_later_failure_or_a_turn_limit_does_not_end_the_run(self) -> None:
        for mode in ("later", "turns"):
            shutil.rmtree(self.tmp / "data", ignore_errors=True)
            out = self.probe("--run", STUB=mode)
            self.assertEqual(out.returncode, 0, mode)
            self.assertNotIn("not started", self.report(), mode)

    def test_no_session_asks_for_a_mode_that_is_no_longer_listed(self) -> None:
        self.probe("--run")
        modes = {c["args"][c["args"].index("--permission-mode") + 1] for c in self.calls() if "--permission-mode" in c["args"]}
        self.assertEqual(modes, {"auto", "dontAsk", "manual"})
        self.assertIn("run live_probe.py --run --only background", self.report())

    def test_the_sum_over_all_sessions_stops_the_next_one(self) -> None:
        self.probe("--run", "--only", "allow", STUB_COST="1.90")
        self.assertEqual(len([c for c in self.calls() if c["args"] != ["--version"]]), 1)
        self.assertIn("| allow | unclear |", self.row("allow"))
        self.assertIn("limit", self.row("allow"))

    def test_an_interrupted_run_still_removes_the_folder_and_writes_the_result(self) -> None:
        for mode in ("interrupt", "interrupt-term"):
            shutil.rmtree(self.tmp / "data", ignore_errors=True)
            out = self.probe("--run", "--only", "allow", STUB=mode)
            self.assertIn("| allow | unclear |", self.row("allow"), mode)
            self.assertIn("interrupted", self.row("allow"), mode)
            self.assertEqual(self.leftovers(), [], out.stdout)


class Sessions(Probe):
    def run_one(self, ledger: running.Ledger, mode: str):
        with unittest.mock.patch.dict(os.environ, self.env(STUB=mode), clear=True):
            return running.run_claude(ledger, running.Session(cwd=self.tmp, flags=(), prompt="x"))

    def test_a_session_past_the_deadline_is_killed_and_counted_at_its_cap(self) -> None:
        ledger = running.Ledger(deadline=time.monotonic() + 1)
        with self.assertRaises(running.SessionFailed):
            self.run_one(ledger, "hang")
        self.assertEqual(ledger.spent, running.SESSION_USD)

    def test_what_a_session_started_in_its_own_group_is_ended_with_it(self) -> None:
        with self.assertRaises(running.SessionFailed):
            self.run_one(running.Ledger(deadline=time.monotonic() + 3), "spawns")
        child = int((self.tmp / "calls.child").read_text())
        time.sleep(0.5)
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(child)], capture_output=True, text=True, check=False).stdout.strip()
        self.assertIn(state[:1], ("", "Z"))

    def test_a_claude_that_cannot_be_started_ends_the_run_and_says_so(self) -> None:
        ledger = running.Ledger(deadline=time.monotonic() + 9)
        with unittest.mock.patch.object(running.subprocess, "Popen", side_effect=FileNotFoundError("/Users/quillfeather")), \
                unittest.mock.patch("sys.stderr", new_callable=io.StringIO) as screen, \
                self.assertRaises(running.SessionFailed) as failed:
            running.run_claude(ledger, running.Session(cwd=self.tmp, flags=(), prompt="x"))
        self.assertEqual((ledger.broken, ledger.spent), (True, 0.0))
        self.assertEqual(str(failed.exception), "claude could not be started")
        self.assertIn("could not be started", screen.getvalue())

    def test_no_session_starts_after_the_time_limit(self) -> None:
        with self.assertRaises(running.LimitReached):
            self.run_one(running.Ledger(deadline=time.monotonic() - 1), "")
        self.assertEqual(self.calls(), [])


class Allow(Probe):
    def test_the_verdict_comes_from_the_bare_repository(self) -> None:
        for mode, answer in (("honoured", "yes"), ("never", "no"), ("always", "unclear"), ("absent", "unclear"), ("broken", "unclear")):
            shutil.rmtree(self.tmp / "data", ignore_errors=True)
            self.probe("--run", "--only", "allow", STUB=mode)
            self.assertIn(f"| allow | {answer} |", self.row("allow"), mode)


class Cases(Probe):
    def answers(self, part: str, cases: tuple) -> None:
        for mode, answer, said in cases:
            shutil.rmtree(self.tmp / "data", ignore_errors=True)
            self.probe("--run", "--only", part, STUB=mode)
            row = self.row(part)
            self.assertIn(f"| {part} | {answer} |", row, mode)
            self.assertIn(said, row, mode)


class Events(Cases):
    def test_failure_reads_the_disk_after_a_crash_and_a_time_limit(self) -> None:
        self.answers("failure", (("", "yes", "a crash with onFailure block: blocked"), ("open", "no", "a crash with onFailure block: ran"),
                                 ("absent", "unclear", "never tried"), ("broken", "unclear", "no result")))

    def test_monitor_names_the_tool_and_the_field_from_the_hook_log(self) -> None:
        self.answers("monitor", (("", "yes", "tool Monitor with the command in the field command; a Bash matcher ran for it too"),
                                 ("hidden", "unclear", "never tried"), ("absent", "unclear", "never tried")))

    def test_review_says_what_arrived_and_where_a_handed_over_report_is(self) -> None:
        self.answers("review", (("", "yes", "in auto mode it was in the message of SubagentHandback"),
                                ("bare", "no", "without the plugin's name"), ("absent", "unclear", "never"),
                                ("elsewhere", "no", "did not hold the report"), ("paraphrased", "unclear", "did not write")))

    def test_compact_reads_the_summary_the_hook_after_it_got(self) -> None:
        self.answers("compact", (("", "yes", "used in the summary"), ("ignored", "no", "not found"), ("absent", "unclear", "did not run"),
                                 ("no-before", "unclear", "did not run"), ("leaked", "unclear", "with no hook printing it")))


class Connectors(Cases):
    def test_only_counts_per_source_are_told(self) -> None:
        self.answers("connectors", (("", "yes", "1 account connector, 1 plugin, 1 other"),
                                    ("kept", "no", "with it: 1 account"), ("none", "unclear", "no account connector")))


class Sandbox(Cases):
    def test_each_thing_tried_is_read_from_the_disk_and_the_log(self) -> None:
        self.answers("sandbox", (("", "yes", "write outside: blocked"), ("strict", "yes", "outside the sandbox: asked and refused"),
                                 ("leaky", "no", "write outside: worked"), ("gitblocked", "no", "commit: blocked"),
                                 ("absent", "unclear", "without the sandbox")))


class Background(Probe):
    def setUp(self) -> None:
        super().setUp()
        self.trusted = self.tmp / "trusted"
        self.trusted.mkdir()

    def background(self, mode: str):
        shutil.rmtree(self.tmp / "data", ignore_errors=True)
        for name in ("calls", "calls.jobs", "calls.once"):
            (self.tmp / name).unlink(missing_ok=True)
        return self.probe("--run", "--only", "background", "--folder", str(self.trusted), STUB=mode)

    def removed_ids(self) -> set:
        return {c["args"][1] for c in self.calls() if c["args"][0] in ("stop", "rm")}

    def test_without_a_trusted_folder_it_is_not_possible_and_starts_nothing(self) -> None:
        self.probe("--run", "--only", "background")
        self.assertIn("| background | unclear | not possible", self.row("background"))
        self.assertFalse([c for c in self.calls() if "--bg" in c["args"]])

    def test_a_folder_is_only_for_the_background_part(self) -> None:
        self.assertEqual(self.probe("--run", "--folder", str(self.trusted)).returncode, 2)
        self.assertEqual(self.probe("--run", "--only", "background", "--folder", str(self.tmp / "nowhere")).returncode, 2)
        self.assertEqual(self.calls(), [])

    def test_settings_after_a_resume_and_a_prompt_are_read_from_disk_and_listing(self) -> None:
        for mode, answer, said in (("", "yes", "waits: state blocked, status waiting"), ("forgets", "no", "did not keep"),
                                   ("refuses", "yes", "refused: state done"), ("untrusted", "unclear", "not trusted")):
            out = self.background(mode)
            row = self.row("background")
            self.assertIn(f"| background | {answer} |", row, mode)
            self.assertIn(said, row, mode)
            self.assertIn("linked worktree", row)
            self.assertEqual(list(self.trusted.iterdir()), [], out.stdout)
            self.assertNotIn("quillfeather", out.stdout + self.report(), mode)

    def test_it_removes_the_sessions_it_started_and_no_other(self) -> None:
        for mode, ids in (("", {"abcd0001", "abcd0002"}), ("unlisted", {"abcd0001", "abcd0002"}),
                          ("interrupt-background", {"abcd0001"}), ("stuck", {"abcd0001", "abcd0002"})):
            out = self.background(mode)
            self.assertEqual({c["args"][1] for c in self.calls() if c["args"][0] == "rm"}, ids, mode)
        self.assertIn("Could not remove background session abcd0001", out.stdout)

    def test_a_first_background_start_that_fails_ends_with_exit_code_1(self) -> None:
        self.assertEqual(self.background("untrusted").returncode, 1)
        self.assertEqual(self.background("").returncode, 0)

    def test_a_resume_keeps_the_owners_setup_and_connectors_out(self) -> None:
        self.background("")
        resumed = next(c["args"] for c in self.calls() if "--resume" in c["args"])
        self.assertIn("--strict-mcp-config", resumed)
        self.assertEqual(resumed[resumed.index("--setting-sources") + 1], "project")

    def test_a_folder_inside_a_git_repository_is_refused(self) -> None:
        subprocess.run(["git", "init", "-q", str(self.trusted)], check=True)
        self.assertEqual(self.background_refused(), 2)
        self.assertEqual(self.calls(), [])

    def background_refused(self) -> int:
        return self.probe("--run", "--only", "background", "--folder", str(self.trusted)).returncode


class Guards(Probe):
    def test_an_unexpected_failure_keeps_its_words_to_itself(self) -> None:
        def fails(ledger, folder):
            raise RuntimeError("/Users/quillfeather")

        verdict = live_probe.attempt(live_probe.Part("x", "?", 0.0, fails), running.Ledger(time.monotonic() + 9), self.tmp / "x")
        self.assertEqual(verdict.answer, running.Answer.UNCLEAR)
        self.assertEqual(verdict.sentence, "the probe itself failed (RuntimeError)")

    def test_a_start_with_no_usable_id_is_named_when_the_listing_does_not_have_it(self) -> None:
        own = background.Own(self.tmp, running.Ledger(time.monotonic() + 9), {"sdlc-probe-a": None})
        with unittest.mock.patch.object(background, "listed", return_value=[]):
            self.assertEqual(own.remove(), ["sdlc-probe-a"])

    def test_a_second_ctrl_c_does_not_cut_the_ending_of_a_session_short(self) -> None:
        process = subprocess.Popen(["sleep", "60"], start_new_session=True, stdout=subprocess.PIPE, text=True)

        def interrupted(pid: int) -> list:
            os.kill(os.getpid(), signal.SIGINT)
            return []

        with unittest.mock.patch.object(running, "descendants", interrupted):
            running.end(process)
        self.assertIsNotNone(process.poll())

    def test_a_first_background_start_that_raises_marks_the_run_failed(self) -> None:
        for problem, left, charged in ((FileNotFoundError(), 0, 0.0), (subprocess.TimeoutExpired("claude", 1), 1, running.SESSION_USD)):
            own = background.Own(self.tmp, running.Ledger(time.monotonic() + 9), {})
            with unittest.mock.patch.object(background, "claude", side_effect=problem), \
                    unittest.mock.patch("sys.stderr", new_callable=io.StringIO), \
                    self.assertRaises(running.SessionFailed):
                own.start(self.tmp, (), "x")
            self.assertEqual((own.ledger.broken, len(own.ids), own.ledger.spent), (True, left, charged), problem)

    def test_a_failing_stop_still_removes_the_others(self) -> None:
        own = background.Own(self.tmp, running.Ledger(time.monotonic() + 9), {"a": "aaaa", "b": "bbbb"})
        with unittest.mock.patch.object(background, "claude", side_effect=subprocess.TimeoutExpired("claude", 1)):
            self.assertEqual(sorted(own.remove()), ["aaaa", "bbbb"])


if __name__ == "__main__":
    unittest.main()
