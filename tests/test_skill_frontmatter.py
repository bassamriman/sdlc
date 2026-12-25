"""A skill never sets the model or effort: the session keeps what fleet.json or the owner gave it."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OTHERS = ("orchestrate", "reflect")  # their own agents remove the lines
SETTINGS = re.compile(r"^(model|effort)\s*:", re.MULTILINE)


def frontmatter(path: Path) -> str:
    return path.read_text().split("---\n")[1]


class Frontmatter(unittest.TestCase):
    def test_no_skill_sets_model_or_effort(self) -> None:
        paths = [p for p in (ROOT / "skills").glob("*/SKILL.md") if p.parent.name not in OTHERS]
        self.assertTrue(paths)
        self.assertEqual([p.parent.name for p in paths if SETTINGS.search(frontmatter(p))], [])

    def test_reviewer_agent_keeps_both(self) -> None:
        found = {m.group(1) for m in SETTINGS.finditer(frontmatter(ROOT / "agents" / "reviewer.md"))}
        self.assertEqual(found, {"model", "effort"})


if __name__ == "__main__":
    unittest.main()
