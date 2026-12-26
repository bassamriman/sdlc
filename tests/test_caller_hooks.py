"""The hooks of the caller work: the fleet's variables stay, the decision records and the shared stash are kept, and a commit of
only a part of the checked files is refused. Run: python3 -m unittest discover -s tests. Python 3.9+."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_0hermetic  # noqa: F401  (first: the sandbox, and scripts/ on the path)

# isort: split

import commitscope
import guard
import test_exact_green as green
import test_safe_commands as safe


def refused(*commands: str) -> tuple:
    return safe.rows("refused", "isolate", "agent", *commands)


def passes(*commands: str) -> tuple:
    return safe.rows("passes", "isolate", "agent", *commands)


class Variables(safe.Hooks):
    def test_code_that_moves_claudes_settings_is_refused_too(self) -> None:
        self.assert_table(refused(safe.code("import os, subprocess\nos.environ['CLAUDE_CONFIG_DIR'] = '/x'\nsubprocess.run(['claude', 'agents'])")))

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
                                  "git update-ref -d refs/stash", "git reflog delete refs/stash@{0}", "git reflog expire --expire=now refs/stash",
                                  "git reflog delete stash@{0}", "git reflog drop stash", "git reflog expire --expire=now --all",
                                  "git update-ref --stdin"))
        self.assert_table(passes("git reflog show stash", "git reflog delete HEAD@{1}", "git reflog expire --expire=now refs/heads/peer"))


class WaysOut(safe.Hooks):
    """Every way out the refusal of a partial commit names is one an agent in a linked worktree may take."""

    def setUp(self) -> None:
        super().setUp()
        subprocess.run([*safe.GIT, "worktree", "add", "-q", "-b", "mine", str(self.own / "tree")], cwd=self.own, check=True,
                       capture_output=True)
        (self.own / "tree" / "left.txt").write_text("x\n")

    def role(self, name: str) -> dict:
        (self.home / "job" / "tmp").mkdir(parents=True, exist_ok=True)
        return {**super().role(name), "CLAUDE_JOB_DIR": str(self.home / "job")}

    def test_add_ignore_move_and_stash_pass(self) -> None:
        self.assert_table(passes(
            "cd tree && git add left.txt", "cd tree && git add -A", "git -C tree add left.txt", "cd tree && echo left.txt >> .gitignore",
            "cd tree && mv left.txt $CLAUDE_JOB_DIR/tmp/", "cd tree && git stash push -u",
        ))


G = "git com" + "mit"
COMMITS = (  # every one of these runs a commit
    f"{G} -m x", f'bash -c "{G} -m x"', f"sh -c '{G} -m x'", f"zsh -c '{G} -m x'", f"eval '{G} -m x'", f"eval {G} -m x",
    f"echo a | xargs {G} -m", f"xargs -I@ sh -c '{G} -m @'", f"find . -name a -exec {G} -m x \\;", f"find . -exec sh -c '{G} -m x' \\;",
    f"env A=1 {G} -m x", f"nohup {G} -m x", f"time {G} -m x", f"nice -n 5 {G} -m x", f"timeout 60 {G} -m x", f"caffeinate -i {G} -m x",
    f"nohup bash -c '{G} -m x'", f"echo $({G} -m x)", f"bash <<'E'\n{G} -m x\nE", f"cat <<'E' | bash\n{G} -m x\nE",
    f"echo 'true; {G} -m x' | sh", f"cat > x.sh <<'E'\n{G} -m x\nE\nbash x.sh", f"cat > notes.py <<'E'\nnothing\nE\n{G} -m x",
    f"true; {{ {G} -m x; }}", f"if true; then {G} -m x; fi",
)
MENTIONS = (  # and none of these does
    f'grep -rn "{G}" scripts', f"grep -n '{G}\\|git push' a.md", f'echo "then run {G} -m x"', f"echo 'a; {G} -m x'",
    f"rg 'x|{G}' .", f"cat > notes.py <<'E'\nfor c in ('git add -A && {G} -m x',): print(c)\nE",
    f"cat > notes.md <<'E'\n{G} -m x\nE", f"cat <<'E' > notes.md\n{G} -m x\nE\necho done", f"python3 - <<'E'\nprint('{G}')\nE",
    f"echo {G}", f"git log --grep='{G}'",
)


class WhatCommits(unittest.TestCase):
    """The commit gate reads what a line runs, not only its outer words."""

    def test_a_commit_handed_to_something_else_is_judged(self) -> None:
        for command in COMMITS:
            with self.subTest(command):
                self.assertTrue(guard.commits(command))

    def test_a_line_that_only_mentions_one_is_not(self) -> None:
        for command in MENTIONS:
            with self.subTest(command):
                self.assertFalse(guard.commits(command))


WRAPPED = ('bash -c "{}"', "sh -c '{}'", "eval '{}'", "echo a | xargs {}", "nohup {}", "nohup bash -c '{}'", "echo $({})", "(timeout 5 {})", "{{ timeout 5 {}; }}",
           "timeout 5 /usr/bin/{}")
ASKS = {**safe.AUTO, "push": "ask", "pr": "ask", "merge": "ask", "branch_delete": "ask", "review": "off"}
GATED = ("git push origin x", "git push origin --delete x", "git branch -D x", "gh pr create --fill", "gh pr merge 3 --squash")


class Handed(safe.Hooks):
    """A push, a PR, a merge and a branch delete are judged the same when something else runs them."""

    def said(self, command: str, env: dict) -> tuple[str, str]:
        event = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.own), "permission_mode": "default"}
        out = subprocess.run([sys.executable, str(safe.ROOT / "scripts" / "guard.py")], input=json.dumps(event), env=env,
                             cwd=self.own, capture_output=True, text=True, check=False)
        found = json.loads(out.stdout)["hookSpecificOutput"] if out.stdout.strip() else {}
        return found.get("permissionDecision", "none"), found.get("permissionDecisionReason", "")

    def same(self, role: str, commands: tuple, env: dict) -> None:
        for command in commands:
            plain = self.said(command, env)
            self.assertIn(plain[0], ("deny", "ask"), f"{role}: {command}")
            for shape in WRAPPED:
                with self.subTest(role=role, command=shape.format(command)):
                    self.assertEqual(self.said(shape.format(command), env), plain)

    def test_a_push_to_main_and_a_forced_push_are_refused_in_the_same_words(self) -> None:
        for role in ("agent", "orchestrator", "outside"):
            forced = ("git push -f origin agent", "git push --force origin main")
            self.same(role, forced if role == "outside" else ("git push origin main", *forced), self.role(role))

    def test_an_ask_gate_asks_for_what_is_handed_on(self) -> None:
        env = {**self.role("outside"), "SDLC_GATES": ",".join(f"{k}={v}" for k, v in ASKS.items())}
        self.same("outside", GATED, env)

    def test_a_merge_handed_to_a_shell_is_never_allowed_outright(self) -> None:
        for shape in WRAPPED:
            command = shape.format(f"gh pr merge 3 --squash --match-head-commit {'a' * 40}")
            with self.subTest(command):
                self.assertNotEqual(self.said(command, self.role("agent"))[0], "allow")


class Judged(unittest.TestCase):
    """Where each commit of a line is judged, and what the line says about it."""

    def setUp(self) -> None:
        self.here = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.here, True)
        self.other = self.here / "other"
        for folder in (self.here, self.other):
            folder.mkdir(exist_ok=True)
            subprocess.run(["git", "init", "-q"], cwd=folder, check=True, capture_output=True)
        (self.here / "sub").mkdir()

    def folders(self, command: str) -> list[Path]:
        return [folder for folder, _ in commitscope.judged(command, str(self.here))]

    def test_a_sure_cd_moves_the_judge(self) -> None:
        self.assertEqual(self.folders("cd other && git commit -m x"), [self.other])

    def test_a_cd_that_may_not_happen_leaves_the_session_judged_too(self) -> None:
        for command in ('cd other && cd "$X" && git commit -m x', "cd other && pushd . && git commit -m x",
                        "false && cd other; git commit -m x", "true || cd other; git commit -m x", "cd other | cat; git commit -m x",
                        "cd nowhere; git commit -m x", 'git -C "$X" commit -m x', "cd other && cd - && git commit -m x",
                        "test -f x && cd other || true; git commit -m x", "test -f x && cd other || git commit -m x",
                        "cd other 2>&1 | cat; git commit -m x", "cd other >/dev/null 2>&1 & git commit -m x",
                        "A=1 false && cd other; git commit -m x",
                        "cd other; save() { git commit -am x; }; save; cd ..; save",
                        "cd other; for d in .. .; do git commit -am x; cd $d; done", "V=`./v.sh` && cd other; git commit -m x"):
            with self.subTest(command):
                self.assertIn(self.here, self.folders(command))

    def test_an_ordinary_line_is_judged_only_where_it_commits(self) -> None:
        for command in ("cd other && git commit -m x || echo failed", "cd other || exit 1; git commit -m x",
                        "cd other >/dev/null 2>&1 && git commit -m x", "cd other && git log | head && git commit -m x",
                        "cd other && git commit -m x; cd ..", "cd other && git commit -m x && cd -",
                        "# commit in other\ncd other && git commit -m x", "set -e\ncd other\ngit commit -m x",
                        "export A=1; B=2 && cd other && git commit -m x"):
            with self.subTest(command):
                self.assertEqual(self.folders(command), [self.other])

    def test_a_cd_in_a_group_or_after_a_keyword_is_followed_and_not_trusted(self) -> None:
        for command in ("(cd other && git commit -m x)", "{ cd other; git commit -m x; }", "if true; then cd other; git commit -m x; fi"):
            with self.subTest(command):
                self.assertEqual(self.folders(command), [self.other, self.here])

    def test_a_group_gives_the_folder_back_when_it_closes(self) -> None:
        for command in ("(cd sub && true) && git add . && git commit -m x", "(cd other && true) && git add . && git commit -m x"):
            with self.subTest(command):
                self.assertEqual(self.folders(command), [self.here])
                self.assertEqual(commitscope.commits(command, self.here)[0].staged, ((self.here, (".",)),))

    def test_a_link_to_a_repository_is_that_repository(self) -> None:
        (self.here / "link").symlink_to(self.other)
        found = commitscope.commits("git -C link reset -q a && cd other && git commit -m x", self.here)[0]
        self.assertIn("git reset", found.untold)

    def test_staging_is_known_by_its_repository_however_the_folder_is_spelled(self) -> None:
        reset = commitscope.commits("cd sub && git reset -q a && cd .. && git commit -m x", self.here)[0]
        self.assertIn("git reset", reset.untold)
        added = commitscope.commits("cd sub && git add . && cd .. && git commit -m x", self.here)[0]
        self.assertEqual(added.staged, ((self.here / "sub", (".",)),))

    def test_an_attached_value_is_no_flag(self) -> None:
        for option in ("-uall", "-Sabc", "-Skeyname"):
            with self.subTest(option):
                commit = commitscope.commits(f"git commit {option} -m x", self.here)[0]
                self.assertEqual((commit.everything, commit.include, commit.untold, commit.paths), (False, False, "", ()))

    def test_dry_run_is_read_as_the_commits_own_option(self) -> None:
        self.assertTrue(commitscope.commits("git commit --dry-run", self.here)[0].dry)
        for command in ('git commit -m "no --dry-run here"', "git add --dry-run a && git commit -m x"):
            with self.subTest(command):
                self.assertFalse(commitscope.commits(command, self.here)[0].dry)

    def test_a_replay_is_given_up_before_the_hook_is(self) -> None:
        with mock.patch.object(commitscope, "REPLAY_S", 0):
            commit = commitscope.Commit(self.here)
            self.assertRaises(commitscope.Untold, commitscope.missing, commit, "0" * 40)

    def test_a_folder_that_is_no_repository_yet_is_said_so(self) -> None:
        found = commitscope.judged("mkdir new && cd new && git init && git commit -m x", str(self.here))
        self.assertIn("not a repository yet", found[0][1].untold)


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
                self.assertIn(".gitignore", self.problems(command))
                self.assertNotIn(".git/", self.problems(command))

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
