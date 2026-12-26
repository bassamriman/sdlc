"""The hooks of the caller work: the fleet's variables stay, the decision records and the shared stash are kept, and a commit of
only a part of the checked files is refused. Run: python3 -m unittest discover -s tests. Python 3.9+."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_0hermetic  # noqa: F401  (first: the sandbox, and scripts/ on the path)
# isort: split

import guard
import test_exact_green as green
import test_safe_commands as safe


def refused(*commands: str) -> tuple:
    return safe.rows("refused", "isolate", "agent", *commands)


def passes(*commands: str) -> tuple:
    return safe.rows("passes", "isolate", "agent", *commands)


class Variables(safe.Hooks):
    def test_a_command_of_the_fleet_keeps_its_variables(self) -> None:
        self.assert_table(refused(
            "env -i git status", "env - git status", "env --ignore-environment gh pr list", "env -u SDLC_AGENT_NAME git push origin agent",
            "env -uSDLC_FLEET_ROOT claude agents", "env --unset=CLAUDECODE python3 scripts/bus.py send all hi",
            "env -i PATH=/bin python3 scripts/fleet.py status", "exec -c git status", "CLAUDECODE= git status",
            "unset CLAUDECODE; python3 scripts/fleet.py sync", "export -n SDLC_AGENT_NAME", "unset -v SDLC_FLEET_ROOT",
            "declare +x SDLC_AGENT_NAME; git status", "read SDLC_AGENT_NAME", "for SDLC_AGENT_NAME in orchestrator; do git log; done",
            "printf -v SDLC_AGENT_NAME x; git status", "nohup env -i git status &", "timeout 5 env -u SDLC_EPIC git status",
            "bash -c 'env -i git status'", "env -i bash -c 'git status'", "env -i find . -exec git status \\;", "sudo git status",
            "python3 -c 'import os,subprocess; os.environ.pop(\"SDLC_AGENT_NAME\"); subprocess.run([\"git\",\"status\"])'",
            "python3 -c 'import subprocess; subprocess.run([\"gh\",\"pr\",\"list\"], env={})'",
        ))

    def test_reading_them_and_a_test_run_without_them_pass(self) -> None:
        self.assert_table(passes(
            "echo $SDLC_AGENT_NAME", "printenv SDLC_FLEET_ROOT", "env | grep SDLC", "declare -p SDLC_EPIC", "export -p", "git status",
            "env -u SDLC_FLEET_ROOT python3 -m unittest discover -s tests", "env -i python3 -m unittest", "env -u HOME git status",
            "export PATH=\"$PATH:/x\"; git status", "read -r first second < notes.md; git log", "read -p \"name: $x\" answer", "read -rp \"$prompt\" answer; git log", "git stash list | while IFS= read -r line; do git log -1; done",
            "for f in *.md; do git log -1 $f; done", "git commit -m 'env -i git is refused' --dry-run",
        ))


class Records(safe.Hooks):
    def test_the_decision_records_are_written_by_the_fleet_alone(self) -> None:
        record = "../../orchestrator/decisions.json"
        (self.home / "fleet" / "orchestrator").mkdir()
        self.assert_table(tuple((c, h, r, e) for role in ("agent", "orchestrator") for c, h, r, e in safe.rows(
            "refused", "isolate", role, f"echo '{{}}' > {record}", "rm ../../orchestrator/decisions.lock", f"cp notes.md {record}",
            f"python3 -c 'open(\"{record}\",\"w\").write(\"[]\")'")))
        self.assert_table(passes(f"cat {record}", "echo x > decisions.json"))

    def test_the_edit_tools_are_refused_too(self) -> None:
        import isolate

        root = self.home / "fleet"
        home = root / "orchestrator"
        home.mkdir()
        with mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": str(root)}):
            for name in ("decisions.json", "decisions.lock", "decisions.tell.lock"):
                self.assertEqual(isolate.edit_decision({"file_path": str(home / name)}, [str(home) + os.sep], str(home)), 2)


class Stash(safe.SharedRepository.__bases__[0]):
    def setUp(self) -> None:
        super().setUp()
        subprocess.run([*safe.GIT, "worktree", "add", "-q", "-b", "peer", str(self.home / "peer-tree")], cwd=self.own, check=True,
                       capture_output=True)

    def test_only_what_is_listed_passes(self) -> None:
        full = "a" * 40
        self.assert_table(passes("git stash", "git stash -u -m mine", "git stash push -u -m mine", "git stash list", "git stash show -p",
                                 "git stash create", "git stash save mine", f"git stash store -m mine {full}", f"git stash apply {full}", "git stash -- notes.md"))
        self.assert_table(refused("git stash pop", "git stash drop", "git stash clear", "git stash branch b", "git stash apply",
                                  "git stash apply stash@{0}", "git stash export --print", "git stash $verb",
                                  "git update-ref -d refs/stash", "git reflog delete refs/stash@{0}", "git reflog expire --expire=now refs/stash"))


class PartialCommit(green.Repo):
    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"SDLC_GATES": "commit=check,record=off", "SDLC_DATA_DIR": str(self.data), "SDLC_FLEET_ROOT": ""})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.stack()
        (self.dir / "a.txt").write_text("two\n")
        (self.dir / "b.txt").write_text("new\n")

    def problems(self, command: str) -> str:
        return "\n".join(guard.commit_problems(command, str(self.dir)))

    def checked(self, *staged: str) -> None:
        if staged:
            green.git(self.dir, "add", *staged)
        self.assertEqual(self.check().returncode, 0)

    def test_a_part_of_the_checked_files_is_refused(self) -> None:
        self.checked("a.txt")
        for command in ("git commit -m x", "git commit -am x", "git commit a.txt -m x", "git add a.txt && git commit -m x"):
            with self.subTest(command):
                self.assertIn("Left out: b.txt", self.problems(command))
                self.assertIn(".git/info/exclude", self.problems(command))

    def test_at_most_three_left_out_files_are_named(self) -> None:
        for name in ("c.txt", "d.txt", "e.txt"):
            (self.dir / name).write_text("x\n")
        self.checked("a.txt")
        self.assertIn("Left out: b.txt, c.txt, d.txt and 1 more", self.problems("git commit -m x"))

    def test_nothing_new_and_sdlc_files_are_let_through(self) -> None:
        self.checked()
        self.assertEqual(self.problems("git commit -m x"), "")  # nothing staged: no new tree
        (self.dir / ".git" / "info" / "exclude").write_text("")
        self.checked("a.txt", "b.txt")
        self.assertEqual(self.problems("git commit -m x"), "")

    def throwaway(self) -> Path:
        other = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, other, True)
        green.committed(other)
        shutil.rmtree(other / ".sdlc")
        (other / "f").write_text("x\n")
        return other

    def test_each_commit_is_judged_by_the_repository_it_goes_to(self) -> None:
        other = self.throwaway()  # this clone is changed and not checked
        self.assertEqual(self.problems(f"git -C {other} add f && git -C {other} commit -m x"), "")
        self.assertEqual(self.problems(f"cd {other} && git checkout -b t && git add f && git commit -m x"), "")
        for command in ("git commit -m x", f"git -C {other} commit -m x && git commit -m x", f"git -C {other} commit -m x; bash -c 'git commit -m y'"):
            with self.subTest(command):
                self.assertIn("tree changed", self.problems(command))

    def test_a_commit_elsewhere_into_a_checked_repository_is_held_to_its_check(self) -> None:
        other = self.throwaway()
        self.assertIn("tree changed", "\n".join(guard.commit_problems(f"git -C {self.dir} commit -m x", str(other))))

    def test_all_of_them_is_let_through_however_it_is_staged(self) -> None:
        self.checked()
        for command in ("git add -A && git commit -m x", "git add . && git commit -q -m 'x; y'", "git add b.txt && git commit -am x",
                        "git add b.txt && git commit a.txt b.txt -m x", "git add -A && git commit -m \"$(cat <<'EOF'\nx\nEOF\n)\""):
            with self.subTest(command):
                self.assertEqual(self.problems(command), "")
        green.git(self.dir, "add", "-A")
        self.assertEqual(self.problems("git commit -m x"), "")
        self.assertEqual(self.problems("git commit --amend --no-edit"), "")

    def test_a_line_that_does_not_say_what_goes_in_is_refused(self) -> None:
        self.checked("-A")
        for command in ("git commit -p -m x", "git add -p && git commit -m x", "git mv a.txt c.txt && git commit -m x",
                        "git reset -q b.txt && git commit -m x"):
            with self.subTest(command):
                self.assertIn("own command", self.problems(command))

    def test_an_overlooked_file_counts_as_changed(self) -> None:
        green.git(self.dir, "update-index", "--assume-unchanged", "a.txt")
        self.checked("-A")
        self.assertNotEqual(self.problems("git commit -m x"), "")


if __name__ == "__main__":
    unittest.main()
