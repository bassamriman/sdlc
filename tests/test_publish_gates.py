"""Gate audit: every outward or irreversible action has a gate; strict asks for all. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import gates  # noqa: E402

ACTIONS = ("push", "pr", "merge", "message", "branch_delete", "launch", "wake", "retire", "clone_delete", "cleanup")


def guard(command: str, spec: str) -> str:
    env = {**os.environ, "SDLC_GATES": spec}
    out = subprocess.run([sys.executable, str(SCRIPTS / "guard.py")], input=json.dumps({"cwd": "/", "tool_input": {"command": command}}),
                         capture_output=True, text=True, env=env).stdout
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else "allow"


class GateAudit(unittest.TestCase):
    def test_every_outward_action_has_a_gate_with_ask_or_auto(self) -> None:
        for action in ACTIONS:
            self.assertIn(gates.parse("")[action], {"ask", "auto"}, action)

    def test_merge_defaults_to_ask_and_a_typo_tightens(self) -> None:
        self.assertEqual(gates.parse("")["merge"], "ask")
        self.assertEqual(gates.parse("merge=autoo")["merge"], "ask")

    def test_strict_preset_asks_everything(self) -> None:
        parsed = gates.parse(gates.encode({"gates": "strict"}))
        self.assertTrue(all(parsed[a] == "ask" for a in ACTIONS), parsed)
        self.assertEqual((parsed["record"], parsed["review"], parsed["diagram"]), ("require", "require", "require"))

    def test_strict_beats_autopilot_and_unknown_preset_is_strict(self) -> None:
        for fleet in ({"gates": "strict", "autopilot": True}, {"gates": "stricct"}):
            self.assertEqual(gates.parse(gates.encode(fleet))["merge"], "ask", fleet)

    def test_autopilot_lifts_every_action_gate(self) -> None:
        parsed = gates.parse(gates.encode({"autopilot": True}))
        self.assertTrue(all(parsed[a] == "auto" for a in ACTIONS), parsed)

    def test_merge_has_its_own_gate_in_guard(self) -> None:
        self.assertEqual(guard("gh pr merge 3 --merge", "pr=auto"), "ask")
        self.assertEqual(guard("gh pr merge 3 --merge", "pr=ask,merge=auto"), "allow")  # merge has its own gate
        self.assertEqual(guard("gh pr merge 3 --merge", "pr=auto,merge=auto"), "allow")
        self.assertEqual(guard("gh pr create --fill", "pr=auto"), "allow")

    def test_fleet_actions_ask_only_when_their_gate_asks(self) -> None:
        for command, gate in (("python3 scripts/fleet.py launch api --run", "launch"), ("python3 scripts/fleet.py wake api hi --run", "wake"),
                              ("python3 scripts/fleet.py retire api --run", "retire"), ("python3 scripts/fleet.py retire api --delete-clone --run", "clone_delete"),
                              ("python3 scripts/fleet.py prune --done --run", "cleanup")):
            self.assertEqual(guard(command, f"{gate}=ask"), "ask", command)
            self.assertEqual(guard(command, f"{gate}=auto"), "allow", command)
        self.assertEqual(guard("python3 scripts/fleet.py wake api hi", "wake=ask"), "allow", "a dry run acts on nothing")


class MergeRuleInPrompt(unittest.TestCase):
    def prompt(self, spec) -> str:
        from test_fleet_slices import make_root, prompt_of
        return prompt_of(make_root(gates=spec))

    def test_ask_tells_the_agent_not_to_merge_and_to_report_pr_open(self) -> None:
        text = self.prompt(None)
        self.assertIn("Do not merge your PR", text)
        self.assertIn("the human or orchestrator merges", text)
        self.assertNotIn("gh pr merge --merge", text)

    def test_auto_tells_the_agent_to_merge_after_green_check_and_review(self) -> None:
        text = self.prompt({"merge": "auto"})
        self.assertIn("gh pr merge --merge", text)
        self.assertIn("once your check is green and the /sdlc:wrap review is done", text)
        self.assertNotIn("Do not merge", text)

    def test_strict_forbids_merging(self) -> None:
        self.assertIn("Do not merge your PR", self.prompt("strict"))


if __name__ == "__main__":
    unittest.main()
