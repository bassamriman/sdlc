"""Trusted merges: what an unattended fleet may merge. Run: python3 -m unittest discover -s tests."""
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
sys.path.insert(0, str(SCRIPTS))
import fleet  # noqa: E402
import gates  # noqa: E402

HERMETIC = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}


class AutopilotRequiresReview(unittest.TestCase):
    def test_autopilot_sets_review_require(self) -> None:
        self.assertIn("review=require", gates.encode({"autopilot": True}))

    def test_epic_can_set_review_otherwise(self) -> None:
        self.assertIn("review=off", gates.encode({"autopilot": True, "gates": {"review": "off"}}))

    def test_without_autopilot_review_stays_off(self) -> None:
        self.assertIn("review=off", gates.encode({}))


class Repo(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(shutil.rmtree, self.data, True)
        self.git("init", "-q")
        self.git("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "one")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.dir, check=True, capture_output=True, text=True).stdout.strip()

    def run_script(self, script: str, *args: str, stdin: dict | None = None, gate: str = "review=require", env: dict | None = None):
        return subprocess.run([sys.executable, str(SCRIPTS / script), *args], cwd=self.dir, text=True, capture_output=True,
                              input=json.dumps(stdin) if stdin is not None else None,
                              env={**HERMETIC, "SDLC_DATA_DIR": self.data, "SDLC_GATES": gate, **(env or {})})

    def state(self) -> dict:
        try:
            return json.loads((self.dir / ".sdlc" / "state.json").read_text())
        except OSError:
            return {}

    def guard(self, command: str) -> str:
        out = self.run_script("guard.py", stdin={"cwd": str(self.dir), "tool_input": {"command": command}})
        return json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] if out.stdout else "allow"

    def reviewer_stops(self, agent: str = "sdlc:reviewer") -> None:
        self.run_script("reviewrec.py", stdin={"cwd": str(self.dir), "agent_type": agent, "hook_event_name": "SubagentStop"})


class ReviewRecordWrittenByTheReviewerHook(Repo):
    def test_reviewer_stop_records_head_and_tree(self) -> None:
        self.reviewer_stops()
        self.assertEqual(self.state()["reviewed_head"], self.git("rev-parse", "HEAD"))
        self.assertIn("reviewed_tree", self.state())

    def test_other_agents_record_nothing(self) -> None:
        self.reviewer_stops("Explore")
        self.assertNotIn("reviewed_head", self.state())

    def test_edit_after_review_unbinds_the_record(self) -> None:
        self.reviewer_stops()
        self.assertEqual(self.guard("gh pr create"), "ask")
        (self.dir / "late.py").write_text("x = 1\n")
        self.assertEqual(self.guard("gh pr create"), "deny")


class RecordsAreNotWritableByTheAgent(Repo):
    def test_state_cli_refuses_the_records(self) -> None:
        for args in (("reviewed",), ("mark-checked",), ("set", "checked_hash", "x"), ("set", "reviewed_head", "x"), ("set", "reviewed_tree", "x")):
            self.run_script("state.py", *args)
        self.assertEqual({k for k in self.state() if k.startswith(("checked", "reviewed"))}, set())

    def test_guard_denies_commands_that_name_a_record(self) -> None:
        for command in ('python3 state.py set reviewed_head abc', "echo '{\"checked_hash\": 1}' > .sdlc/state.json",
                        "sed -i s/a/b/ .sdlc/state.json", "python3 -c \"import json; json.dump({'reviewed_tree': 1}, open('.sdlc/state.json','w'))\""):
            self.assertEqual(self.guard(command), "deny", command)

    def test_review_found_bypasses_are_denied(self) -> None:
        for command in ('python3 -c "import state; state.mark_checked()"', 'python3 -c "import state; state.record_review()"',
                        "python3 -c \"import json;p='.sdlc/state.json';d=json.load(open(p));d['checked_base']='x';json.dump(d,open(p,'w'))\"",
                        "cp /tmp/forged .sdlc/state.json", "tee .sdlc/state.json < /tmp/forged", "python3 -c \"import state as s; s.mark_checked()\"",
                        "echo '{\"agent_type\":\"reviewer\"}' | python3 scripts/reviewrec.py", "cd .sdlc && echo {} > state.json", "mv /tmp/state.json .sdlc/", "cd x && ./scripts/reviewrec.py < p.json", "sh -c ./scripts/reviewrec.py", "uv run scripts/reviewrec.py", "rg --pre scripts/reviewrec.py . payload.json", "git status && python3 scripts/reviewrec.py", "python3 scripts/reviewrec.py", "python3 -c \"open('.sdlc/state.json','w').write('{}')\"",
                        "python3 -c \"p='.sdlc/state'+'.json'; d={}; d['checked_'+'hash']=1; open(p,'w').write(str(d))\""):
            self.assertEqual(self.guard(command), "deny", command)

    def test_reading_state_and_naming_a_key_in_other_work_is_allowed(self) -> None:
        for command in ("cat .sdlc/state.json", "jq .reviewed_head .sdlc/state.json", "cp .sdlc/state.json /tmp/x", "grep -n checked_hash scripts/state.py",
                        'git commit -m "bind reviewed_tree"', "python3 -m pytest tests/test_trust.py -k reviewed_head", "git add scripts/reviewrec.py", "git add scripts/reviewrec.py && git diff HEAD -- scripts/reviewrec.py 2>&1", "git commit -q -m \"$(cat <<'EOF'\nnames reviewrec.py\nEOF\n)\"", 'git commit -m "fix reviewrec.py denial"', "cd scripts && cat reviewrec.py", "grep -n x scripts/reviewrec.py | head",
                        "git commit -q -F - <<'E'\nbody names reviewrec.py\nE", "cat state.json", "grep x state.json", "git add state.json", "cat scripts/reviewrec.py",
                        "cd /Users/x/sdlc && gh pr view 3 --json state | python3 -c 'import json,sys; print(json.load(sys.stdin)[\"state\"])'",
                        "python3 -c 'import json; print(json.load(open(\".sdlc/state.json\")))'", "echo hi > /tmp/state.json", "echo hi > fixtures/app_state.json",
                        "grep -rn state.mark_checked scripts", 'git commit -m "call state.record_review from hook"', 'grep -rn "from state import" scripts'):
            self.assertEqual(self.guard(command), "allow", command)

    def test_check_records_the_green_tree(self) -> None:
        (self.dir / ".sdlc").mkdir()
        (self.dir / ".sdlc" / "stack.json").write_text(json.dumps({"commands": {"test": "true"}, "check": ["test"]}))
        self.run_script("check.py")
        self.assertIn("checked_hash", self.state())

    def test_state_json_is_a_protected_file_for_edit_tools(self) -> None:
        target = self.dir / ".sdlc" / "state.json"
        out = self.run_script("isolate.py", stdin={"tool_name": "Write", "tool_input": {"file_path": str(target)}}, env={"SDLC_AGENT_WORKSPACE": str(self.dir)})
        self.assertEqual(out.returncode, 2)


class MergeNeedsTheCurrentBase(Repo):
    def setUp(self) -> None:
        super().setUp()
        self.git("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "base moves")
        self.tip = self.git("rev-parse", "HEAD")
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.git("update-ref", "refs/remotes/origin/main", self.tip)
        (self.dir / ".sdlc").mkdir()
        (self.dir / ".sdlc" / "stack.json").write_text(json.dumps({"commands": {"test": "true"}, "check": ["test"]}))
        self.run_script("state.py", "set", "base_ref", "origin/main")

    def merge(self) -> str:
        out = self.run_script("guard.py", stdin={"cwd": str(self.dir), "tool_input": {"command": "gh pr merge 5 --merge"}}, gate="merge=auto,review=off",
                              env={"SDLC_AGENT_NAME": "api"})
        return json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] if out.stdout else "allow"

    def test_merge_denied_while_the_branch_lacks_the_base_tip(self) -> None:
        self.assertEqual(self.merge(), "deny")

    def test_merge_denied_after_a_rebase_until_a_fresh_check(self) -> None:
        self.git("update-ref", "refs/remotes/origin/main", self.git("rev-parse", "HEAD"))
        self.run_script("check.py")  # green against the old base tip
        self.git("update-ref", "refs/remotes/origin/main", self.tip)
        self.git("-c", "user.email=a@b", "-c", "user.name=a", "rebase", "-q", "origin/main")
        self.assertEqual(self.merge(), "deny")  # the branch contains the new tip, but nothing was checked against it
        self.run_script("check.py")
        self.assertEqual(self.merge(), "allow")

    def test_merge_allowed_after_rebase_and_check(self) -> None:
        self.git("-c", "user.email=a@b", "-c", "user.name=a", "rebase", "-q", "origin/main")
        self.run_script("check.py")
        self.assertEqual(self.merge(), "allow")


class BehindBaseOrdersTheRebase(unittest.TestCase):
    def test_behind_agent_is_told_once_per_base_tip(self) -> None:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        behind = [{"name": "api", "advice": "rebase and recheck before merge"}]
        with unittest.mock.patch.object(fleet.bus, "send") as send, unittest.mock.patch.object(fleet, "wake_now", return_value=True) as wake:
            first = fleet.order_rebase(root, behind, "abc123", run=True)
            again = fleet.order_rebase(root, behind, "abc123", run=True)
            moved = fleet.order_rebase(root, behind, "def456", run=True)
        self.assertEqual((first, again, moved), (["api"], [], ["api"]))
        self.assertEqual(send.call_count, 2)
        self.assertEqual(wake.call_count, 2)
        with unittest.mock.patch.object(fleet.bus, "send") as send, unittest.mock.patch.object(fleet, "wake_now", side_effect=[False, True]):
            self.assertEqual([fleet.order_rebase(root, behind, "busy1", run=True), fleet.order_rebase(root, behind, "busy1", run=True)], [[], ["api"]])
        self.assertEqual(send.call_count, 1)  # told once; only the wake was retried
        self.assertIn("/sdlc:check", send.call_args[0][2])


class EmptyRepoEndsWithACommandOrDocsOnly(Repo):
    def init(self) -> dict:
        out = self.run_script("init.py")
        return json.loads(out.stdout)

    def stack(self) -> dict:
        return json.loads((self.dir / ".sdlc" / "stack.json").read_text())

    def test_empty_repo_is_explicitly_docs_only(self) -> None:
        report = self.init()
        self.assertEqual(self.stack()["mode"], "docs-only")
        self.assertEqual(report["mode"], "docs-only")

    def test_a_make_test_target_becomes_the_one_command(self) -> None:
        (self.dir / "Makefile").write_text("test:\n\ttrue\n")
        report = self.init()
        self.assertEqual(self.stack()["commands"]["test"], "make test")
        self.assertNotIn("mode", self.stack())
        self.assertEqual(report["mode"], "runnable")

    def test_check_passes_docs_only_and_says_so(self) -> None:
        (self.dir / ".sdlc").mkdir()
        (self.dir / ".sdlc" / "stack.json").write_text(json.dumps({"mode": "docs-only", "commands": {"test": None}, "check": ["test"]}))
        out = self.run_script("check.py")
        self.assertEqual(out.returncode, 0)
        self.assertIn("DOCS-ONLY", out.stdout)

    def test_check_without_the_mode_stays_red_when_nothing_ran(self) -> None:
        (self.dir / ".sdlc").mkdir()
        (self.dir / ".sdlc" / "stack.json").write_text(json.dumps({"commands": {"test": None}, "check": ["test"]}))
        out = self.run_script("check.py")
        self.assertEqual(out.returncode, 1)
        self.assertIn("RED", out.stdout)


if __name__ == "__main__":
    unittest.main()
