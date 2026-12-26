"""Fleet follow-ups: own-branch-only pushes, merge_by, merge the base after a push, the hook-allow probe. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import subprocess
import unittest

import rows
from test_auto import SCRIPTS, Fleet


class PushTarget(Fleet):
    def setUp(self) -> None:
        super().setUp()
        self.fleet(autopilot=True, gates={"review": "off"})

    def test_an_agent_pushes_only_its_own_branch_to_its_publish_remote(self) -> None:
        other = self.tmp / "fleet" / "api" / "scratch"
        other.mkdir()
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        commands = ("git push", "git push origin", "git push origin main", "git push upstream feat", "git push .. feat",
                        "git push origin feat:main", "git push origin feat other", "git push --all origin",
                        "git push --tags origin feat", "git push --mirror origin", "git push --repo=x origin feat", "git push origin --delete main",
                        "git -c remote.origin.url=x push origin feat", "GIT_DIR=/x git push origin feat", "cd ../scratch && git push origin feat",
                        "git -C ../scratch push origin feat", "git push origin feat && git push origin main", "git push origin $(x)")
        for (command, mode), (decision, reason) in rows.each(lambda row: self.hook("guard.py", "Bash", {"command": row[0]}, row[1]),
                                                            [(command, mode) for command in commands for mode in ("default", "auto")]):
            self.assertEqual(decision, "deny", f"{command} ({mode})")
            self.assertIn("feat", reason)

    def test_review_findings_are_refused(self) -> None:
        for command, got in rows.each(lambda command: self.guard(command, "default"), ("git push origin feat\ngit push origin main", "timeout 60 git push origin main", "env -i git push origin main",
                        "/usr/bin/git push origin main", "nice git push origin main", "bash -c 'git push origin main'",
                        "git --config-env=remote.origin.push=PU push origin feat", "git -c alias.p=push p origin main", "pushd .. && git push origin feat",
                        "git config remote.origin.push refs/heads/feat:refs/heads/main && git push origin feat", "echo $(git push origin main)")):
            self.assertEqual(got, "deny", command)
        for command in ("git config alias.p push", "git config remote.origin.push refs/heads/feat:refs/heads/main"):
            self.git(*command.split()[1:])
            self.assertEqual(self.guard("git p origin main" if "alias" in command else "git push origin feat"), "deny", command)

    def test_second_review_findings_are_refused(self) -> None:
        self.git("config", "alias.y", "push")
        self.git("config", "alias.x", "y")
        for command in ("echo git push origin main | sh", "printf 'cat <<EOF | bash\ngit push origin main\nEOF' | sh",
                        "script -q /dev/null git push origin main", "taskpolicy -b git push origin main",
                        "python3 -c \"import os; os.system('git push origin main')\"", "git x origin main", 'X=.; git -C "$X" x origin main',
                        "git send-pack https://example.com/r.git HEAD:refs/heads/main", "git subtree push --prefix=. origin main",
                        "export GIT_DIR=/x/.git; git push origin feat", "GIT_CONFIG_COUNT=1; git push origin feat"):
            self.assertEqual(self.guard(command, "default"), "deny", command)

    def test_head_is_the_own_branch_when_it_is_checked_out(self) -> None:
        self.assertNotEqual(self.guard("git push -u origin HEAD"), "deny")
        self.git("switch", "-q", "-c", "elsewhere")
        self.assertEqual(self.guard("git push -u origin HEAD"), "deny")

    def test_text_that_only_mentions_a_push_is_not_one(self) -> None:
        for command in ("echo git push origin main", "git log --grep push", "git commit -m 'git push origin main'",
                        "cat > notes <<'EOF'\ngit push origin main\nEOF", "git status\ngit push origin feat"):
            self.assertNotIn("publish remote", self.hook("guard.py", "Bash", {"command": command})[1], command)

    def test_another_agents_worktree_is_not_the_own_clone(self) -> None:
        self.git("worktree", "add", "-q", "-b", "web", str(self.tmp / "web"))
        self.assertEqual(self.guard(f"git -C {self.tmp / 'web'} push origin HEAD:feat"), "deny")

    def test_its_own_branch_still_goes_through(self) -> None:
        for command in ("git push -u origin feat", "git push origin --delete feat"):
            self.assertEqual(self.guard(command, "auto"), "allow", command)
        for command in ("git push origin HEAD:feat", "git push origin feat:refs/heads/feat", "git push origin feat 2>&1 | tail -3", "git push origin feat\necho done", f"cd {self.repo} && git push origin feat"):
            self.assertEqual(self.guard(command, "auto"), "", command)

    def test_the_publish_remote_replaces_origin(self) -> None:
        self.git("remote", "add", "github", "git@github.com:o/api.git")
        self.assertEqual(self.guard("git push github feat", "auto"), "allow")
        self.assertEqual(self.guard("git push origin feat", "auto"), "deny")

    def test_the_orchestrator_is_not_an_agent(self) -> None:
        (self.root / "orchestrator").mkdir()
        self.assertNotEqual(self.guard("git push origin feature", "default", self.env("orchestrator")), "deny")
        self.assertEqual(self.guard("git push origin main", "default", self.env("orchestrator")), "deny", "the base changes through a PR")


class NoFleetFile(Fleet):
    def test_an_agent_without_fleet_json_neither_pushes_nor_merges(self) -> None:
        (self.root / ".sdlc" / "fleet.json").unlink()
        for command in ("git push origin feat", "gh pr merge --merge"):
            self.assertEqual(self.guard(command, env=self.env(SDLC_GATES="push=auto,merge=auto")), "deny", command)


class MergeBy(Fleet):
    def merge(self, mode: str = "auto") -> str:
        return self.guard("gh pr merge --merge", mode)

    def prompt(self) -> str:
        return self.script("fleet.py", "launch", "api").stdout

    def test_a_fleet_with_an_orchestrator_merges_through_it(self) -> None:
        (self.root / "orchestrator").mkdir()
        self.fleet(autopilot=True)
        for mode in ("default", "auto"):
            self.assertEqual(self.merge(mode), "deny")
        self.assertIn("Do not merge your PR", self.prompt())
        self.assertNotIn("draft PR", self.prompt())

    def test_merge_by_agent_lets_it_merge_its_own_ready_pr(self) -> None:
        (self.root / "orchestrator").mkdir()
        self.fleet(autopilot=True, merge_by="agent")
        self.assertEqual(self.merge(), "allow")
        self.assertIn("merge your own PR", self.prompt())
        self.assertNotIn("draft PR", self.prompt())

    def test_a_merge_anywhere_in_the_line_is_seen(self) -> None:
        (self.root / "orchestrator").mkdir()
        self.fleet(autopilot=True, gates={"review": "off"})
        for command in ("gh pr create --fill && gh pr merge --merge", "gh -R o/api pr merge 3", "timeout 9 gh pr merge --merge",
                        "gh api -X PUT repos/o/api/pulls/3/merge", "sh -c 'gh pr merge --merge'", "gh mm 12 --squash",
                        "gh api -X PUT 'repos/o/api/pulls/3/mer'ge"):
            self.assertEqual(self.guard(command, "default"), "deny", command)

    def test_gh_commands_that_cannot_merge_are_not_read_as_merges(self) -> None:
        (self.root / "orchestrator").mkdir()
        self.fleet(autopilot=True)
        for command in ("gh ext list", "gh extensions list", "gh agent-task list", "gh preview prompter", "gh discussion list", "gh licenses",
                        "gh skill list", "gh help accessibility"):
            self.assertNotEqual(self.guard(command, "default"), "deny", command)
        for command in ("gh mm 12", "gh ext exec mm 12", "gh extension exec mm"):
            decision, reason = self.hook("guard.py", "Bash", {"command": command})
            self.assertEqual(decision, "deny", command)
            self.assertIn("alias or extension", reason, command)

    def test_a_typo_and_an_explicit_orchestrator_tighten(self) -> None:
        for value in ("agnet", "orchestrator"):
            self.fleet(autopilot=True, merge_by=value)
            self.assertEqual(self.merge(), "deny", value)

    def test_without_an_orchestrator_nothing_changes(self) -> None:
        self.fleet(autopilot=True)
        self.assertEqual(self.merge(), "allow")


class MergeAfterPush(Fleet):
    def test_prompt_skill_order_and_denial_say_merge_the_base_in(self) -> None:
        skill = (SCRIPTS.parent / "skills" / "rebase" / "SKILL.md").read_text()
        prompt = self.script("fleet.py", "launch", "api").stdout
        order = (SCRIPTS / "fleet_waves.py").read_text().split("def order_rebase")[1].split("def watcher_alive")[0]
        for text in (skill, prompt):
            self.assertIn("never rebase a pushed branch", text)
            self.assertIn("the owner runs", text)
        self.assertIn("never rebase a pushed branch", order)
        self.assertNotIn("--force-with-lease", order)
        self.assertLess(skill.count("\n"), 30)


class OwnStateFile(Fleet):
    """A project's own state.json is not the check or review record."""

    def run_code(self, body: str, cwd: str = "") -> str:
        event = {"cwd": cwd or str(self.repo), "tool_name": "Bash", "tool_input": {"command": f"python3 - <<'EOF'\n{body}\nEOF"}}
        out = self.script("guard.py", stdin=event).stdout
        return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else ""

    def test_writing_or_editing_around_an_own_state_file_is_allowed(self) -> None:
        for body in ('Path("src/app/state.json").write_text("{}")', 'Path("game_state.json").write_text("{}")',
                     'p = Path("src/store.py")\np.write_text(p.read_text().replace("x", "open(\'data/state.json\')"))'):
            self.assertEqual(self.run_code(body), "", body)

    def test_the_record_is_still_guarded(self) -> None:
        for body in ('Path(".sdlc/state.json").write_text("{}")', 'os.chdir(".sdlc")\nopen("state.json", "w")',
                     '(Path(".sdlc") / "state.json").write_text("{}")'):
            self.assertEqual(self.run_code(body), "deny", body)
        self.assertEqual(self.run_code('open("state.json", "w")', str(self.repo / ".sdlc")), "deny")
        for body in ('for p in Path(".").rglob("state.json"): p.write_text("{}")', 'for p in glob.glob(".*/state.json"): shutil.copy("/tmp/s", p)',
                     'for d, _, f in os.walk("."): "state.json" in f and open(d + "/state.json", "w")',
                     'for d in Path(".").iterdir(): (d / "state.json").write_text("{}")', 'open("state.json", "w")',
                     'fs.readdirSync(".").map(d => fs.writeFileSync(d + "/state.json", "{}"))', 'open("sta" "te" if 0 else "state" + ".json", "w")'):
            self.assertEqual(self.run_code(body), "deny", body)


class Skills(Fleet):
    def skill(self, name: str) -> str:
        return (SCRIPTS.parent / "skills" / name / "SKILL.md").read_text()

    def test_done_looks_for_the_branch_on_the_publish_remote(self) -> None:
        self.assertIn("ls-remote --exit-code --heads <remote> <branch>", self.skill("pr"))

    def test_rebase_says_how_to_tell_a_pushed_branch(self) -> None:
        self.assertIn("git ls-remote --exit-code --heads <remote> <branch>", self.skill("rebase"))
        self.assertLess(self.skill("rebase").count("\n"), 30)


STUB = """#!/usr/bin/env python3
# stands in for claude: asks the settings' hook about the command, then pushes as MODE says
import json, os, subprocess, sys
mode = os.environ["MODE"]
if mode == "broken":
    sys.exit(1)
if mode != "absent":
    hooks = json.load(open(sys.argv[sys.argv.index("--settings") + 1]))["hooks"]["PreToolUse"][0]["hooks"]
    command = sys.argv[-1].split("Bash tool: ")[1].split("\\n")[0]
    out = subprocess.run(hooks[0]["command"], shell=True, input=json.dumps({"tool_input": {"command": command}}), capture_output=True, text=True).stdout
    if mode == "always" or (mode == "honoured" and "allow" in out):
        subprocess.run(command, shell=True, capture_output=True)
"""


class Probe(Fleet):
    def probe(self, mode: str, *args: str):
        (self.stubs / "claude").write_text(STUB)
        return self.script("e2e_allow.py", *args, env=self.env(MODE=mode))

    def test_the_verdict_comes_from_what_reached_the_remote(self) -> None:
        for mode, verdict, code in (("honoured", "HONOURED", 0), ("never", "NOT HONOURED", 1), ("always", "INCONCLUSIVE", 2), ("absent", "INCONCLUSIVE", 2), ("broken", "INCONCLUSIVE", 2)):
            out = self.probe(mode, "--run")
            self.assertEqual((out.stdout.split(":")[0], out.returncode), (verdict, code), out.stderr)

    def test_without_run_nothing_starts(self) -> None:
        out = self.probe("always")
        self.assertIn("--run", out.stdout)
        self.assertNotIn("INCONCLUSIVE", out.stdout)


if __name__ == "__main__":
    unittest.main()
