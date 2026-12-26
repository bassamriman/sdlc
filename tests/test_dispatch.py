"""One dispatcher process per hook event answers exactly what the separate hook scripts answered. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
HERMETIC = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}
URL = "https://github.com/o/r/pull/7"


class Dispatch(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(shutil.rmtree, self.data, True)
        subprocess.run(["git", "init", "-q"], cwd=self.dir, check=True)
        self.env = {**HERMETIC, "SDLC_DATA_DIR": self.data}

    def run_script(self, args: list, event, env: dict | None = None):
        raw = event if isinstance(event, str) else json.dumps({"cwd": str(self.dir), **event})
        return subprocess.run([sys.executable, str(SCRIPTS / args[0]), *args[1:]], cwd=self.dir, input=raw, text=True, capture_output=True, env={**self.env, **(env or {})})

    def dispatch(self, name: str, event, env: dict | None = None):
        return self.run_script(["dispatch.py", name], event, env)

    def test_a_pre_tool_decision_is_the_guards_own_answer(self) -> None:
        event = {"tool_name": "Bash", "tool_input": {"command": "git push origin x"}}
        alone, merged = self.run_script(["guard.py"], event), self.dispatch("PreToolUse", event)
        self.assertIn("permissionDecision", alone.stdout)
        self.assertEqual((merged.returncode, merged.stdout), (alone.returncode, alone.stdout))

    def test_a_blocked_commit_still_exits_2_with_the_guards_message(self) -> None:
        (self.dir / ".sdlc").mkdir()
        (self.dir / "a.py").write_text("x = 1\n")
        event = {"tool_name": "Bash", "tool_input": {"command": "git commit -m x"}}
        alone, merged = self.run_script(["guard.py"], event), self.dispatch("PreToolUse", event)
        self.assertEqual((alone.returncode, merged.returncode), (2, 2))
        self.assertEqual(merged.stderr, alone.stderr)

    def test_a_pre_tool_event_that_cannot_be_read_fails_closed(self) -> None:
        self.assertEqual(self.dispatch("PreToolUse", "{bad").returncode, 2)

    def test_a_pre_tool_event_without_a_tool_fails_closed(self) -> None:
        self.assertEqual(self.dispatch("PreToolUse", "").returncode, 2)
        self.assertEqual(self.dispatch("PreToolUse", {"tool_input": {}}).returncode, 2)

    def test_a_decision_and_extra_context_travel_in_one_json_object(self) -> None:
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import dispatch
        ask = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask", "permissionDecisionReason": "r"}})
        note = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "c"}})
        merged = dispatch.merge("PreToolUse", [ask, note, "plain"])
        self.assertEqual(len([l for l in merged.splitlines() if l.startswith("{")]), 1)
        self.assertEqual(json.loads(merged.splitlines()[-1])["hookSpecificOutput"]["additionalContext"], "c")

    def test_isolation_still_denies_a_write_outside_the_workspace(self) -> None:
        env = {"SDLC_AGENT_WORKSPACE": str(self.dir)}
        event = {"tool_name": "Write", "tool_input": {"file_path": "/etc/elsewhere/x.txt"}}
        alone, merged = self.run_script(["isolate.py"], event, env), self.dispatch("PreToolUse", event, env)
        self.assertEqual(alone.returncode, 2)
        self.assertEqual((merged.returncode, merged.stderr), (2, alone.stderr))

    def test_the_strictest_of_two_decisions_wins(self) -> None:
        env = {"SDLC_AGENT_WORKSPACE": str(self.dir)}
        event = {"tool_name": "Bash", "tool_input": {"command": "git push origin x; export SDLC_GATE=off"}}
        out = json.loads(self.dispatch("PreToolUse", event, env).stdout)["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")

    def test_a_bash_call_runs_the_prlink_and_the_recorder(self) -> None:
        self.run_script(["record.py", "on"], "")
        event = {"tool_name": "Bash", "tool_input": {"command": "gh pr create --draft"}, "tool_response": {"stdout": URL + "\n"}}
        out = self.dispatch("PostToolUse", event)
        self.assertIn(URL, json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(json.loads((self.dir / ".sdlc" / "state.json").read_text())["pr_url"], URL)
        self.assertTrue((Path(self.data) / "usage.jsonl").exists())

    def test_a_skill_call_sets_the_phase(self) -> None:
        (self.dir / ".sdlc").mkdir()
        self.dispatch("PostToolUse", {"tool_name": "Skill", "tool_input": {"skill": "sdlc:red"}})
        self.assertEqual(json.loads((self.dir / ".sdlc" / "state.json").read_text()).get("phase"), "build")

    def test_a_scan_finding_blocks_an_edit(self) -> None:
        source = self.dir / "a.py"
        source.write_text('password = "hunter2hunter2"\n')
        event = {"tool_name": "Write", "tool_input": {"file_path": str(source)}}
        alone, merged = self.run_script(["scan.py"], event), self.dispatch("PostToolUse", event)
        self.assertEqual((alone.returncode, merged.returncode), (2, 2))
        self.assertEqual(merged.stderr, alone.stderr)

    def test_a_prompt_is_recorded_and_the_nudge_stays_silent_outside_a_fleet(self) -> None:
        self.run_script(["record.py", "on"], "")
        out = self.dispatch("UserPromptSubmit", {"hook_event_name": "UserPromptSubmit", "prompt": "boot the service", "session_id": "s"})
        self.assertEqual((out.returncode, out.stdout), (0, ""))
        self.assertTrue((Path(self.data) / "usage.jsonl").exists())

    def test_unread_messages_reach_the_agent_at_a_prompt(self) -> None:
        root = self.dir / "fleet"
        (root / "me").mkdir(parents=True)
        env = {"SDLC_FLEET_ROOT": str(root), "SDLC_AGENT_WORKSPACE": str(root / "me"), "SDLC_AGENT_NAME": "me"}
        sender = {**env, "SDLC_AGENT_NAME": "orchestrator", "SDLC_AGENT_WORKSPACE": str(root / "orchestrator")}
        owner = str(Path(__file__).with_name("asowner.py"))  # no session stands behind this send
        self.run_script([owner, "bus.py", "send", "me", "hello there"], "", sender)
        out = self.dispatch("UserPromptSubmit", {"prompt": "go", "session_id": "s"}, env)
        self.assertIn("hello there", out.stdout)

    def test_an_unknown_event_or_tool_is_silent_and_allowed(self) -> None:
        self.assertEqual(self.dispatch("PreToolUse", {"tool_name": "Read", "tool_input": {}}).returncode, 0)
        self.assertEqual(self.dispatch("Nonsense", {}).returncode, 0)


class RepoRoot(unittest.TestCase):
    """state.root runs on every hook call, so it finds the repository by walking up, not by starting git."""

    def setUp(self) -> None:
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        self.dir = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def root(self, cwd: Path) -> Path:
        import state
        with unittest.mock.patch.object(state.subprocess, "run", side_effect=AssertionError("git was started")):
            return state.root(str(cwd))

    def test_a_nested_folder_resolves_to_the_repository_top(self) -> None:
        (self.dir / ".git").mkdir()
        (self.dir / "a" / "b").mkdir(parents=True)
        self.assertEqual(self.root(self.dir / "a" / "b"), self.dir)

    def test_a_worktree_marker_file_counts_as_a_repository(self) -> None:
        (self.dir / ".git").write_text("gitdir: /elsewhere\n")
        self.assertEqual(self.root(self.dir), self.dir)

    def test_outside_any_repository_the_folder_itself_is_the_root(self) -> None:
        with unittest.mock.patch.object(Path, "exists", lambda self: False):
            self.assertEqual(self.root(self.dir), self.dir)


class LazyImports(unittest.TestCase):
    def test_an_edit_outside_a_fleet_never_loads_the_fleet_module(self) -> None:
        code = "import sys; sys.path.insert(0, sys.argv[1]); import notify, prlink, scan; print('fleet' in sys.modules)"
        out = subprocess.run([sys.executable, "-c", code, str(SCRIPTS)], capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "False", out.stderr)


ROOT = SCRIPTS.parent


class Wiring(unittest.TestCase):
    def entries(self, event: str) -> list:
        return json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"][event]

    def test_each_busy_event_starts_one_process_that_dispatches(self) -> None:
        for event in ("UserPromptSubmit", "PreToolUse", "PostToolUse"):
            commands = [h["command"] for entry in self.entries(event) for h in entry["hooks"]]
            self.assertEqual(commands, [f'python3 "${{CLAUDE_PLUGIN_ROOT}}/scripts/dispatch.py" {event}'], event)

    def test_the_pre_tool_gate_still_blocks_when_it_cannot_run(self) -> None:
        self.assertEqual([h.get("onFailure") for h in self.entries("PreToolUse")[0]["hooks"]], ["block"])

    def test_every_tool_the_old_wiring_matched_still_reaches_the_dispatcher(self) -> None:
        matched = lambda event: set("|".join(e["matcher"] for e in self.entries(event)).split("|"))
        self.assertTrue({"Bash", "Write", "Edit", "MultiEdit", "NotebookEdit", "SendMessage"} <= matched("PreToolUse"))
        self.assertTrue({"Bash", "Write", "Edit", "MultiEdit", "Skill"} <= matched("PostToolUse"))


if __name__ == "__main__":
    unittest.main()
