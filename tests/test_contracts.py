"""Skill-vs-gate contract: every literal command in the pr, rebase and save skills goes through the PreToolUse hooks under autopilot and under
strict. A skill that tells an agent to run something the gates then trip over stops an unattended session. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import re
import unittest

import rows
from test_auto import SCRIPTS, Fleet

SKILLS = SCRIPTS.parent / "skills"
SHA = "0123456789abcdef0123456789abcdef01234567"
FILLED = {"${CLAUDE_PLUGIN_ROOT}": str(SCRIPTS.parent), "[--pr <url>]": "--pr https://github.com/o/r/pull/1", "<branch>": "feat", "<base branch>": "main",
          "<base_sha>": SHA, "<base>": "main", "<sha>": SHA, "<value>": "pr-open", "<imperative, under 72 chars>": "Add it"}
GATED = re.compile(r"git push |gh pr (create|merge) |git branch -D |fleet\.py\" retire ")


def literal_commands() -> list:
    found = []
    for skill in ("pr", "rebase", "save"):
        for command in re.findall(r"`((?:git|gh|python3) [^`]+)`", (SKILLS / skill / "SKILL.md").read_text()):
            for placeholder, value in FILLED.items():
                command = command.replace(placeholder, value)
            if "<" not in command and "..." not in command:
                found.append(command)
    return found


class Hooks(Fleet):
    def decide(self, command: str, mode: str) -> tuple:
        return self.hook("dispatch.py PreToolUse", "Bash", {"command": command}, mode)

    def hook(self, script: str, tool: str, tool_input: dict, mode: str, env: dict | None = None) -> tuple:
        event = {"cwd": str(self.repo), "tool_name": tool, "tool_input": tool_input, "permission_mode": mode}
        out = self.script(*script.split(), stdin=event, env=env)
        self.assertEqual(out.returncode, 0, f"{tool_input}: {out.stderr}")
        if not out.stdout:
            return "", ""
        body = json.loads(out.stdout)["hookSpecificOutput"]
        return body["permissionDecision"], body["permissionDecisionReason"]

    def reviewed(self) -> None:
        self.script("reviewrec.py", stdin={"cwd": str(self.repo), "agent_type": "sdlc:reviewer"})


class Contracts(Hooks):
    def test_the_skills_still_name_every_gated_step(self) -> None:
        gated = [c for c in literal_commands() if GATED.search(c)]
        for needle in ("git push -u origin feat", "gh pr create --draft", "git branch -D feat", "--delete feat", "retire", "git push origin feat"):
            self.assertTrue(any(needle in c for c in gated), needle)

    def test_autopilot_runs_every_skill_command_and_approves_the_gated_ones(self) -> None:
        self.fleet(autopilot=True)
        self.reviewed()
        for command, (decision, reason) in rows.each(lambda command: self.decide(command, "auto"), literal_commands()):
            self.assertEqual(decision, "allow" if GATED.search(command) else "", f"{command}: {reason}")

    def test_strict_unattended_refuses_each_gated_step_with_the_next_one(self) -> None:
        self.fleet(gates="strict")
        self.reviewed()
        for command, (decision, reason) in rows.each(lambda command: self.decide(command, "auto"), literal_commands()):
            if GATED.search(command):
                self.assertEqual(decision, "deny", command)
                self.assertIn("status blocked:", reason, command)
            else:
                self.assertEqual(decision, "", f"{command}: {reason}")

    def test_strict_interactive_asks_for_each_gated_step(self) -> None:
        self.fleet(gates="strict")
        self.reviewed()
        for command, got in rows.each(lambda command: self.decide(command, "default"), filter(GATED.search, literal_commands())):
            self.assertEqual(got[0], "ask", command)


class ReviewGateFalsePositives(Hooks):
    def setUp(self) -> None:
        super().setUp()
        self.fleet(autopilot=True)
        self.reviewed()

    def test_the_own_head_and_a_cd_into_the_same_repo_are_not_another_branch(self) -> None:
        for command in ("gh pr create --head feat", "gh pr create --head=feat", 'gh pr create -H "feat" --title "then; cd /x && git merge"',
                        f"cd {self.repo} && gh pr create", "cd . && gh pr create --draft"):
            self.assertNotEqual(self.decide(command, "auto")[0], "deny", command)

    def test_another_head_or_folder_is_still_denied(self) -> None:
        for command in ("gh pr create --head other", "gh pr create -Hother", "sh -c 'true; git switch other' && gh pr create", 'gh pr create --title "$(git switch other)"', "gh pr create --head feat --head other", "cd /tmp && gh pr create",
                        f"cd {self.repo} && git merge x && gh pr create", "cd . && cd .. && gh pr create"):
            self.assertEqual(self.decide(command, "auto")[0], "deny", command)


del Fleet  # imported only as the base class; unittest must not collect test_auto's fixture twice
if __name__ == "__main__":
    unittest.main()
