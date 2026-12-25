"""guard.py names the true reason for a refusal and lets harmless lines pass. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
HERMETIC = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}
BUS = "python3 /p/scripts/bus.py send orchestrator"
HOOK = "scripts/reviewrec.py"


def heredoc(opening: str, body: str, end: str = "EOF") -> str:
    return f"{opening} <<'{end}'\n{body}\n{end}"


PASSES = (
    f'{BUS} "the checked_hash record is stale"',
    f'{BUS} "{HOOK} refuses a quoted name; see > it"',
    f"cd sub && {BUS} 'never run state.py set checked_hash x'",
    f'{BUS} "$(cat <<\'EOF\'\nimport state is in {HOOK}; mark_checked too\nEOF\n)"',
    'python3 "${CLAUDE_PLUGIN_ROOT}/scripts/bus.py" send all "checked_base moved"',
    f'git commit -q -m "call state.record_review from {HOOK}; a > b"',
    f'git add docs/x.md && git commit -m "{HOOK} < stdin"',
    heredoc("git commit -q -F -", f"import state\n{HOOK} < payload"),
    "python3 -c 'import json; print(json.load(open(\".sdlc/state.json\"))[\"checked_hash\"])'",
    heredoc("python3 -", "p = 'scripts/x.py'\ns = open(p).read().replace('import os\\n', 'import os\\nimport state\\n')\nopen(p, 'w').write(s)"),
    heredoc("python3", "from pathlib import Path\nPath('scripts/x.py').write_text('''\nimport state\nstate.mark_checked()\n''')"),
    "python3 -c 'open(\"docs/x.md\", \"w\").write(\"the gates live in fleet.json\")'",
    f"sed -n 10,20p {HOOK}",
    f"cd sub && sed -n '1,5p' {HOOK} docs/x.md | head -3",
    f"sed -n 1,5p {HOOK}; cat {HOOK}",
    "grep -n mark_checked scripts/state.py",
    f"cat {HOOK} | sort -u -r | head -3",
    f"sed -n 1,5p {HOOK} | sort",
    heredoc("python3", "s = open('scripts/x.py', encoding='utf-8').read()  # reads checked_hash\nopen('scripts/x.py', 'w', encoding='utf-8').write(s)"),
)

REFUSED = (
    f'{BUS} "$(cat <<\'EOF\'\n)"; python3 {HOOK}; echo "\nEOF\n)"',  # macOS bash runs the second command
    "python3 -c 'print(\"mark_checked\")'",
    heredoc("python3 x.py", "import state\nstate.mark_checked()"),
    heredoc("python3 -", "open('.sdlc/state.json', 'w').write('{}')"),
    f"sed -n p {HOOK}",
    f"sed -n '1,5p;1e sh' {HOOK}",
)


class RecordGuard(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(shutil.rmtree, self.data, True)
        for folder in ("sub", "scripts"):
            (self.dir / folder).mkdir()
        (self.dir / "scripts" / "x.py").write_text("import os\n")

    def answer(self, command: str) -> str:
        out = subprocess.run([sys.executable, str(SCRIPTS / "guard.py")], input=json.dumps({"cwd": str(self.dir), "tool_input": {"command": command}}),
                             cwd=self.dir, text=True, capture_output=True, env={**HERMETIC, "SDLC_DATA_DIR": self.data, "SDLC_GATES": "commit=off"}, check=False)
        self.assertEqual(out.returncode, 0, out.stderr)
        return "refused" if "check and review records" in out.stdout else "passes"

    def test_a_hard_link_to_the_record_is_the_record(self) -> None:
        (self.dir / ".sdlc").mkdir()
        (self.dir / ".sdlc" / "state.json").write_text("{}")
        os.link(self.dir / ".sdlc" / "state.json", self.dir / "notes.md")
        self.assertEqual(self.answer("python3 -c 'open(\"notes.md\",\"w\").write(\"checked_hash\")'"), "refused")

    def test_a_cd_the_shell_reads_differently_is_not_followed(self) -> None:
        (self.dir / ".sdlc").mkdir()
        (self.dir / ".sdlc" / "state.json").write_text("{}")
        (self.dir / "real" / "sub").mkdir(parents=True)
        (self.dir / "dlink").symlink_to(self.dir / "real" / "sub")
        (self.dir / "note.md").symlink_to(self.dir / ".sdlc" / "state.json")  # the shell's `cd dlink/..` stays here
        for folder in ("dlink/..", "/.vol/1/2"):
            with self.subTest(folder=folder):
                self.assertEqual(self.answer(f"cd {folder} && python3 -c 'open(\"note.md\",\"w\").write(\"checked_hash\")'"), "refused")

    def test_harmless_lines_pass(self) -> None:
        for command in PASSES:
            with self.subTest(command=command):
                self.assertEqual(self.answer(command), "passes")

    def test_near_misses_stay_refused(self) -> None:
        for command in REFUSED:
            with self.subTest(command=command):
                self.assertEqual(self.answer(command), "refused")



FLEET = {"SDLC_AGENT_NAME": "api"}
RECORDED = "git commit -m 'x\n\nAssumptions:\n- none\nDesign: docs/design/x.md\nPitfalls:\n- none'"


class Repo(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(shutil.rmtree, self.data, True)
        self.git("init", "-q")
        self.commit("one")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", *args], cwd=self.dir, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message: str) -> None:
        self.git("commit", "-q", "--allow-empty", "-m", message)

    def run_script(self, script: str, stdin: dict | None = None, **env: str):
        return subprocess.run([sys.executable, str(SCRIPTS / script)], cwd=self.dir, text=True, capture_output=True, check=False,
                              input=json.dumps(stdin) if stdin else None, env={**HERMETIC, "SDLC_DATA_DIR": self.data, **env})

    def guard(self, command: str, **env: str):
        return self.run_script("guard.py", {"cwd": str(self.dir), "tool_input": {"command": command}}, **env)


class RefusedCommit(Repo):
    def setUp(self) -> None:
        super().setUp()
        (self.dir / ".sdlc").mkdir()
        (self.dir / ".sdlc" / "stack.json").write_text(json.dumps({"commands": {"test": "true"}, "check": ["test"]}))
        (self.dir / "x.py").write_text("x = 1\n")
        self.run_script("check.py")

    def refused(self, command: str, **env: str) -> str:
        out = self.guard(command, **env)
        self.assertEqual(out.returncode, 2, out.stderr)
        return out.stderr

    def test_a_missing_design_file_does_not_say_the_tree_changed(self) -> None:
        said = self.refused(RECORDED)
        self.assertIn("docs/design/", said)
        self.assertNotIn("tree changed", said)

    def test_a_missing_record_and_a_stale_tree_are_both_named_record_first(self) -> None:
        (self.dir / "x.py").write_text("x = 2\n")
        said = self.refused("git commit -m x")
        self.assertLess(said.index("commit lacks"), said.index("tree changed"))

    def test_a_missing_diagram_is_named_with_the_record(self) -> None:
        said = self.refused("git commit -m x", SDLC_GATES="diagram=require")
        self.assertIn("commit lacks Assumptions:", said)
        self.assertIn("architecture diagram", said)
        self.assertNotIn("tree changed", said)

    def test_a_fleet_session_is_not_told_to_turn_the_gate_off(self) -> None:
        (self.dir / ".sdlc" / "stack.json").write_text("not json")
        said = self.refused(RECORDED, **FLEET)
        self.assertIn("could not run", said)
        self.assertNotIn("SDLC_GATE=off", said)
        self.assertIn("SDLC_GATE=off", self.refused(RECORDED))


class RefusedReview(Repo):
    def reason(self, command: str = "gh pr create") -> str:
        out = self.guard(command, SDLC_GATES="review=require")
        self.assertIn('"deny"', out.stdout, out.stderr)
        return json.loads(out.stdout)["hookSpecificOutput"]["permissionDecisionReason"]

    def review(self) -> None:
        self.run_script("reviewrec.py", {"cwd": str(self.dir), "agent_type": "sdlc:reviewer"})

    def test_another_branch_in_head(self) -> None:
        self.review()
        self.assertIn("another branch in --head", self.reason("gh pr create --head other"))

    def test_a_command_that_moves_head_is_quoted(self) -> None:
        self.review()
        self.assertIn("`git pull`", self.reason("git pull && gh pr create"))
        self.assertIn("`cd /`", self.reason("cd / && gh pr create"))
        self.assertIn("`git checkout other`", self.reason("true;\r\ngit checkout other\ngh pr create"))

    def test_no_review_recorded(self) -> None:
        self.assertIn("no review is recorded", self.reason())

    def test_the_review_covered_another_commit(self) -> None:
        self.review()
        covered = self.git("rev-parse", "HEAD")[:7]
        self.commit("two")
        self.assertIn(f"the review covered {covered} and HEAD is {self.git('rev-parse', 'HEAD')[:7]}", self.reason())

    def test_uncommitted_changes_since_the_review(self) -> None:
        self.review()
        (self.dir / "late.py").write_text("x = 1\n")
        self.assertIn("uncommitted changes since the review", self.reason())

if __name__ == "__main__":
    unittest.main()
