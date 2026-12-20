"""One check per repo: a declared step that cannot start is red, red-on-base steps are ratcheted, sdlc.check.json is the
definition and the green record is bound to it. Run: python3 -m unittest discover -s tests."""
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


def findings(n: int) -> str:
    return f"echo 'Found {n} errors.'; exit 1"


class Repo(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp()).resolve()
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(shutil.rmtree, self.data, True)
        subprocess.run(["git", "init", "-q"], cwd=self.dir, check=True)
        (self.dir / ".sdlc").mkdir()

    def stack(self, **definition) -> None:
        (self.dir / ".sdlc" / "stack.json").write_text(json.dumps(definition))

    def check(self):
        return subprocess.run([sys.executable, str(SCRIPTS / "check.py")], cwd=self.dir, text=True, capture_output=True, check=False,
                              env={**HERMETIC, "SDLC_DATA_DIR": self.data})

    def lint(self, command: str, **more):
        self.stack(check=["lint"], commands={"lint": command}, **more)
        return self.check()


class Steps(Repo):
    def test_a_declared_lint_tool_that_cannot_start_is_red(self) -> None:
        out = self.lint("no-such-tool-xyz check .")
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("MISSING lint", out.stdout)
        self.assertNotIn("GREEN", out.stdout)

    def test_a_ratcheted_step_passes_while_the_count_does_not_grow(self) -> None:
        for count in (3, 2):
            out = self.lint(findings(count), ratchet={"lint": 3})
            self.assertEqual(out.returncode, 0, out.stdout)
            self.assertIn(f"RATCHET lint: {count} of at most 3", out.stdout)

    def test_a_ratcheted_step_is_red_when_the_count_grows(self) -> None:
        out = self.lint(findings(4), ratchet={"lint": 3})
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("4", out.stdout)

    def test_a_ratcheted_step_with_no_readable_count_is_red(self) -> None:
        self.assertEqual(self.lint("echo crashed; exit 1", ratchet={"lint": 3}).returncode, 1)

    def test_a_ratcheted_step_that_cannot_start_is_red(self) -> None:
        self.assertEqual(self.lint("echo 'Found 1 errors.'; no-such-tool-xyz", ratchet={"lint": 3}).returncode, 1)

    def test_a_step_can_declare_how_its_count_is_read(self) -> None:
        self.assertEqual(self.lint("echo 'bad: 2'; exit 1", ratchet={"lint": 2}, count={"lint": r"bad: (\d+)"}).returncode, 0)


class Definition(Repo):
    def define(self, **definition) -> None:
        (self.dir / "sdlc.check.json").write_text(json.dumps(definition))

    def test_the_tracked_definition_replaces_the_stack_file(self) -> None:
        self.stack(check=["test"], commands={"test": "true"})
        self.define(check=["test"], commands={"test": "exit 1"})
        out = self.check()
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("FAIL test: exit 1", out.stdout)

    def test_a_definition_needs_no_stack_file(self) -> None:
        self.define(check=["test"], commands={"test": "true"})
        self.assertEqual(self.check().returncode, 0)

    def test_a_declared_step_without_a_command_is_red(self) -> None:
        self.define(check=["test", "lint"], commands={"test": "true"})
        out = self.check()
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("MISSING lint", out.stdout)

    def test_a_malformed_definition_stops_the_gate(self) -> None:
        self.stack(check=["test"], commands={"test": "true"})
        for body in ("{", "[]", '{"check": "test"}'):
            (self.dir / "sdlc.check.json").write_text(body)
            out = self.check()
            self.assertEqual(out.returncode, 2, body + out.stdout + out.stderr)
            self.assertIn("sdlc.check.json", out.stdout)


class Record(Repo):
    COMMIT = 'git commit -m "x" -m "Assumptions: none. Pitfalls: none."'

    def define(self, **definition) -> None:
        (self.dir / "sdlc.check.json").write_text(json.dumps(definition))

    def commit(self):
        event = {"cwd": str(self.dir), "tool_name": "Bash", "tool_input": {"command": self.COMMIT}}
        return subprocess.run([sys.executable, str(SCRIPTS / "guard.py")], cwd=self.dir, input=json.dumps(event), text=True,
                              capture_output=True, env={**HERMETIC, "SDLC_DATA_DIR": self.data}, check=False)

    def record(self) -> dict:
        return json.loads((self.dir / ".sdlc" / "state.json").read_text())

    def test_the_green_record_holds_the_definition_hash_and_each_verdict(self) -> None:
        self.define(check=["test", "lint"], commands={"test": "true", "lint": findings(1)}, ratchet={"lint": 1})
        self.assertEqual(self.check().returncode, 0)
        self.assertEqual(self.record()["checked_steps"], {"test": "pass", "lint": "ratchet"})
        self.assertRegex(self.record()["checked_definition"], r"^[0-9a-f]{40}$")

    def test_a_changed_definition_blocks_the_commit_until_checked_again(self) -> None:
        self.stack(check=["test"], commands={"test": "true"})
        self.assertEqual(self.check().returncode, 0)
        self.assertEqual(self.commit().returncode, 0)
        self.stack(check=["test"], commands={"test": "true # weaker"})  # .sdlc is outside the tree hash
        self.assertEqual(self.commit().returncode, 2)
        self.assertEqual(self.check().returncode, 0)
        self.assertEqual(self.commit().returncode, 0)

    def test_a_record_without_a_definition_hash_does_not_open_the_gate(self) -> None:
        self.stack(check=["test"], commands={"test": "true"})
        self.assertEqual(self.check().returncode, 0)
        old = {k: v for k, v in self.record().items() if k != "checked_definition"}
        (self.dir / ".sdlc" / "state.json").write_text(json.dumps(old))
        self.assertEqual(self.commit().returncode, 2)

    def test_the_cli_cannot_write_the_new_records(self) -> None:
        subprocess.run([sys.executable, str(SCRIPTS / "state.py"), "set", "checked_definition", "abc"], cwd=self.dir, check=True, capture_output=True)
        state = self.dir / ".sdlc" / "state.json"
        self.assertNotIn("checked_definition", state.read_text() if state.exists() else "")


class Protected(Repo):
    FILES = ("sdlc.check.json", ".sdlc/stack.json")

    def hook(self, script: str, tool: str, *, fleet: bool = True, **tool_input):
        event = {"cwd": str(self.dir), "tool_name": tool, "tool_input": tool_input}
        agent = {"SDLC_AGENT_NAME": "api", "SDLC_AGENT_WORKSPACE": str(self.dir)} if fleet else {}
        return subprocess.run([sys.executable, str(SCRIPTS / script)], cwd=self.dir, input=json.dumps(event), text=True,
                              capture_output=True, env={**HERMETIC, "SDLC_DATA_DIR": self.data, **agent}, check=False)

    def denied(self, command: str, *, fleet: bool = True) -> bool:
        out = self.hook("guard.py", "Bash", fleet=fleet, command=command)
        self.assertEqual(out.returncode, 0, out.stderr)
        return '"deny"' in out.stdout

    def test_isolate_denies_the_edit_tools(self) -> None:
        (self.dir / ".sdlc" / "plan.md").write_text("p")
        self.stack(check=[], commands={})
        for name in self.FILES:
            out = self.hook("isolate.py", "Edit", file_path=str(self.dir / name))
            self.assertEqual(out.returncode, 2, name)
            self.assertIn("check definition", out.stderr)

    def test_guard_denies_shell_writes(self) -> None:
        for command in (
            "echo '{}' > sdlc.check.json", "cat x >> ./sdlc.check.json", "printf x | tee .sdlc/stack.json", "rm sdlc.check.json",
            "mv other.json sdlc.check.json", "cp /tmp/x.json .sdlc/stack.json", "sed -i '' s/a/b/ sdlc.check.json",
            "cd .sdlc && echo x > stack.json", f"echo x > {self.dir}/sdlc.check.json",
            "python3 -c \"open('sdlc.check.json','w').write('{}')\"",
            "python3 - <<'PY'\nfrom pathlib import Path\nPath('.sdlc/stack.json').write_text('{}')\nPY",
        ):
            self.assertTrue(self.denied(command), command)

    def test_guard_lets_reads_and_mentions_through(self) -> None:
        for command in (
            "cat sdlc.check.json", "cat .sdlc/stack.json > /tmp/copy.json", "git add sdlc.check.json", "git diff main -- sdlc.check.json",
            "grep ratchet sdlc.check.json | head", "cp sdlc.check.json /tmp/copy.json", "echo x > other-stack.json",
            "cat > notes.md <<'EOF'\nrun: echo x > sdlc.check.json\nEOF",
        ):
            self.assertFalse(self.denied(command), command)

    def test_a_session_outside_a_fleet_is_not_gated(self) -> None:
        self.assertFalse(self.denied("echo '{}' > .sdlc/stack.json", fleet=False))


class Init(Repo):
    """init runs each candidate command on the untouched base before writing it."""

    def setUp(self) -> None:
        super().setUp()
        shutil.rmtree(self.dir / ".sdlc")

    def pack(self, **commands) -> dict:
        return {"pack": "t", "commands": commands, "check": list(commands)}

    def write(self, **commands) -> dict:
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import init
        with unittest.mock.patch.dict(os.environ, {**HERMETIC, "SDLC_DATA_DIR": self.data}, clear=True), unittest.mock.patch.object(init, "settle_generic", lambda root, pack: pack):
            return init.write_stack(self.dir, self.pack(**commands))

    def test_a_command_that_cannot_start_is_not_written_and_its_step_is_red(self) -> None:
        stack = self.write(test="true", lint="no-such-tool-xyz .")
        self.assertIsNone(stack["commands"]["lint"])
        self.assertEqual(stack["unavailable"], {"lint": "no-such-tool-xyz ."})
        out = self.check()
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("MISSING lint", out.stdout)

    def test_a_step_red_on_base_is_ratcheted(self) -> None:
        stack = self.write(test="true", lint=findings(7))
        self.assertEqual(stack["ratchet"], {"lint": 7})
        self.assertEqual(self.check().returncode, 0)

    def test_a_red_step_with_no_count_stays_and_stays_red(self) -> None:
        stack = self.write(test="exit 1")
        self.assertEqual((stack["commands"]["test"], stack["ratchet"]), ("exit 1", {}))

    def test_a_dirty_tree_is_not_the_base_so_nothing_is_ratcheted(self) -> None:
        (self.dir / "edited.py").write_text("x\n")
        self.assertEqual(self.write(lint=findings(7))["ratchet"], {})

    def test_a_branch_with_commits_over_the_base_is_not_the_base(self) -> None:
        git = lambda *a: subprocess.run(["git", "-c", "user.email=t@t.t", "-c", "user.name=t", *a], cwd=self.dir, check=True, capture_output=True)
        git("commit", "-q", "--allow-empty", "-m", "base")
        git("branch", "-M", "main")
        git("checkout", "-q", "-b", "work")
        git("commit", "-q", "--allow-empty", "-m", "mine")
        self.assertEqual(self.write(lint=findings(7))["ratchet"], {})

    def test_a_tool_installed_later_is_picked_up_by_the_next_init(self) -> None:
        self.write(test="true", lint="tools/lint.sh")
        (self.dir / "tools").mkdir()
        (self.dir / "tools" / "lint.sh").write_text("#!/bin/sh\nexit 0\n")
        (self.dir / "tools" / "lint.sh").chmod(0o755)
        stack = self.write(test="true", lint="tools/lint.sh")
        self.assertEqual((stack["commands"]["lint"], stack["unavailable"]), ("tools/lint.sh", {}))

    def test_a_repo_with_a_tracked_definition_is_not_probed(self) -> None:
        (self.dir / "sdlc.check.json").write_text(json.dumps({"check": ["test"], "commands": {"test": "true"}}))
        stack = self.write(test="touch probed")
        self.assertFalse((self.dir / "probed").exists())
        self.assertEqual(stack["commands"]["test"], "touch probed")


class ThisRepo(unittest.TestCase):
    def test_the_tracked_definition_covers_tests_plugin_types_and_lint(self) -> None:
        found = json.loads((SCRIPTS.parent / "sdlc.check.json").read_text())
        self.assertEqual(found["check"], ["test", "test39", "typecheck", "types", "lint"])
        self.assertTrue(all(found["commands"].get(name) for name in found["check"]))
        self.assertIn("/usr/bin/python3", found["commands"]["test39"])
        self.assertEqual(sorted(found["ratchet"]), ["lint", "types"])


class ReviewFindings(Repo):
    def test_a_run_that_could_not_load_its_tests_is_never_ratcheted(self) -> None:
        for output in ("!!! Interrupted: 1 error during collection !!!\n1 error in 0.1s", "ImportError: Failed to import test module: t\nFAILED (errors=1)"):
            self.assertEqual(self.lint(f"printf '%s\\n' '{output}'; exit 1", ratchet={"lint": 4}).returncode, 1, output)

    def test_a_quoted_source_line_does_not_count_as_a_load_failure(self) -> None:
        quoted = '12 | NOT_RUN = "Interrupted:|during collection|ImportError while importing"'
        out = self.lint(f"echo '{quoted}'; echo 'Found 2 errors.'; exit 1", ratchet={"lint": 2})
        self.assertEqual(out.returncode, 0, out.stdout)

    def test_the_last_summary_line_of_the_output_is_the_one_counted(self) -> None:
        out = self.lint("echo 'Found 0 errors'; echo '9 failed in 0.1s'; exit 1", ratchet={"lint": 4})
        self.assertEqual(out.returncode, 1, out.stdout)

    def test_a_count_regex_needs_exactly_one_group(self) -> None:
        for pattern in (r"bad: \d+", r"(bad): (\d+)", "("):
            out = self.lint("true", count={"lint": pattern})
            self.assertEqual(out.returncode, 2, pattern + out.stdout + out.stderr)


class ReviewDenials(Protected):
    def test_guard_denies_the_other_ways_to_write(self) -> None:
        for command in (
            "bash -c 'echo {} > sdlc.check.json'", 'sh -c "rm .sdlc/stack.json"', "eval 'echo x > sdlc.check.json'",
            "git checkout origin/main -- sdlc.check.json", "git restore --source=HEAD~3 sdlc.check.json", "dd if=x of=sdlc.check.json",
        ):
            self.assertTrue(self.denied(command), command)


class DefinitionMerge(Repo):
    """A change to the tracked definition is merged by a human, whatever the merge gate says."""

    def setUp(self) -> None:
        super().setUp()
        self.git("commit", "-q", "--allow-empty", "-m", "base")
        self.git("branch", "-M", "main")
        self.git("checkout", "-q", "-b", "work")

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-c", "user.email=t@t.t", "-c", "user.name=t", *args], cwd=self.dir, check=True, capture_output=True)

    def merge_decision(self, changed: str) -> str:
        (self.dir / changed).write_text(json.dumps({"check": ["test"], "commands": {"test": "true"}}))
        self.git("add", changed)
        self.git("commit", "-q", "-m", "change")
        fleet = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, fleet, True)
        (fleet / ".sdlc").mkdir()
        (fleet / ".sdlc" / "fleet.json").write_text(json.dumps({"base": "main", "autopilot": True, "agents": [{"name": "api", "branch": "work"}]}))
        env = {**HERMETIC, "SDLC_DATA_DIR": self.data, "SDLC_AGENT_NAME": "api", "SDLC_FLEET_ROOT": str(fleet), "SDLC_AGENT_WORKSPACE": str(self.dir)}
        self.stack(check=["test"], commands={"test": "true"})
        for script in (["state.py", "base"], ["check.py"]):
            subprocess.run([sys.executable, str(SCRIPTS / script[0]), *script[1:]], cwd=self.dir, env=env, check=True, capture_output=True)
        event = {"cwd": str(self.dir), "tool_name": "Bash", "permission_mode": "bypassPermissions", "tool_input": {"command": "gh pr merge --merge"}}
        out = subprocess.run([sys.executable, str(SCRIPTS / "guard.py")], cwd=self.dir, input=json.dumps(event), text=True,
                             capture_output=True, env=env, check=True).stdout
        return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else "none"

    def test_an_agent_cannot_merge_its_own_change_to_the_definition(self) -> None:
        self.assertEqual(self.merge_decision("sdlc.check.json"), "deny")

    def test_any_other_change_keeps_the_merge_gate(self) -> None:
        self.assertEqual(self.merge_decision("other.json"), "allow")


if __name__ == "__main__":
    unittest.main()
