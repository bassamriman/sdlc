"""The plugin's docs lead with the fleet mission; rarely used verbs say when to use them."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPARSE = ("clarify", "debug", "par", "ide", "telemetry", "arch", "standards")


def description(verb: str) -> str:
    text = (ROOT / "skills" / verb / "SKILL.md").read_text()
    return re.search(r"^description: (.*)$", text, re.M).group(1)


class Mission(unittest.TestCase):
    def test_docs_lead_with_fleet_mission(self) -> None:
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())["description"].lower()
        self.assertIn("fleet", plugin.split(".")[0])
        spec = (ROOT / "SPEC.md").read_text()
        goal = spec.split("## Goal")[1].split("##")[0].lower()
        self.assertIn("fleet", goal.split(".")[0])
        self.assertIn("gate", goal)
        constraint = [x for x in spec.splitlines() if x.startswith("2. ")][0].lower()
        self.assertIn("policy", constraint)
        self.assertNotIn("why` after any diff", constraint)
        readme = (ROOT / "README.md").read_text()
        self.assertLess(readme.index("fleet"), readme.index("single"))
        self.assertLess(readme.index("**Fleet of agents on one epic"), readme.index("**Single task"))


class Descriptions(unittest.TestCase):
    def test_sparse_verbs_say_when_to_use(self) -> None:
        for verb in SPARSE:
            desc = description(verb)
            self.assertRegex(desc, r"\bUse (when|after|before|for|to|inside)\b", verb)
            self.assertLessEqual(len(desc), 400, verb)

    def test_clarify_and_debug_name_the_fleet_case(self) -> None:
        for verb in ("clarify", "debug"):
            self.assertIn("agent", description(verb).lower(), verb)

    def test_every_skill_under_30_lines(self) -> None:
        for path in (ROOT / "skills").glob("*/SKILL.md"):
            self.assertLess(len(path.read_text().splitlines()), 30, path)


if __name__ == "__main__":
    unittest.main()
