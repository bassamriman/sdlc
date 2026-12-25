"""The plugin's docs lead with the fleet mission; rarely used verbs say when to use them."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPARSE = ("clarify", "debug", "par", "ide", "telemetry", "arch", "standards")


def start(folder: Path, event: dict | None = None, **env: str) -> subprocess.CompletedProcess:
    """One SessionStart run with a hermetic environment: no inherited SDLC_ variable, and telemetry under the folder."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}
    (folder / "data").mkdir(exist_ok=True)
    (folder / "data" / "plugin-fetch.at").touch()  # a fresh marker: no test starts a git fetch of this checkout
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "session.py")], cwd=folder, text=True, capture_output=True, check=False,
                          input=json.dumps({"cwd": str(folder), **(event or {})}),
                          env={**clean, "SDLC_DATA_DIR": str(folder / "data"), **env})


def member(root: Path, name: str) -> dict:
    """The environment of one fleet session, its folder under the fleet root."""
    (root / name).mkdir(exist_ok=True)
    return {"SDLC_FLEET_ROOT": str(root), "SDLC_AGENT_NAME": name, "SDLC_AGENT_WORKSPACE": str(root / name)}


def without_drift(out: str) -> list[str]:
    """The start text less the line about this checkout's own commits, which another session can change at any time."""
    return [line for line in out.splitlines() if "behind its origin" not in line]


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


class Settings(unittest.TestCase):
    def test_no_claim_that_skills_run_low(self) -> None:
        for name in ("README.md", "SPEC.md"):
            text = (ROOT / name).read_text().lower()
            self.assertNotRegex(text, r"skills? (runs?|is) on sonnet", name)
            self.assertNotRegex(text, r"skills?\b[^.]*\blow effort", name)


class SessionStart(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp()).resolve()

    def outbox(self, sender: str, to: str, text: str) -> None:
        (self.root / sender).mkdir(exist_ok=True)
        row = {"ts": "2026-01-01T00:00:00+00:00", "to": to, "text": text}
        (self.root / sender / "outbox.jsonl").write_text(json.dumps(row) + "\n")

    def test_fleet_start_does_not_order_inbox(self) -> None:
        env = member(self.root, "api")
        self.outbox("orchestrator", "api", "go")
        out = start(self.root / "api", **env).stdout
        self.assertIn("you are api; 1 unread message(s)", out)
        self.assertRegex(out, r'Send: python3 "[^"]*/scripts/bus\.py" send <agent\|all\|orchestrator> <text>')
        self.assertNotRegex(out, r'bus\.py"? inbox')

    def test_a_standing_agent_keeps_the_command_to_read(self) -> None:
        env = member(self.root, "watch")
        (self.root / ".sdlc").mkdir()
        spec = {"name": "watch", "repo": "r", "source": {"type": "jsonl", "path": "reports.jsonl"}}
        (self.root / ".sdlc" / "fleet.json").write_text(json.dumps({"standing": [spec]}))
        self.assertRegex(start(self.root / "watch", **env).stdout, r'bus\.py" inbox')

    def test_load_does_not_order_inbox(self) -> None:
        self.assertNotIn('bus.py" inbox', (ROOT / "skills" / "load" / "SKILL.md").read_text())

    def test_orchestrator_gets_no_init_line(self) -> None:
        env = member(self.root, "orchestrator")
        out = start(self.root / "orchestrator", **env)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("you are orchestrator", out.stdout)
        self.assertNotIn("/sdlc:init", out.stdout)

    def test_an_agent_without_a_stack_file_is_told_to_init(self) -> None:
        env = member(self.root, "api")
        subprocess.run(["git", "init", "-q"], cwd=self.root / "api", check=True)
        self.assertIn("Stack pack: none, run /sdlc:init", start(self.root / "api", **env).stdout)


class StartRow(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp()).resolve()
        self.data = self.dir / "data"

    def rows(self) -> list[dict]:
        log = self.data / "usage.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def switch_on(self) -> None:
        self.data.mkdir(exist_ok=True)
        (self.data / "telemetry.on").touch()

    def test_compact_start_writes_one_row(self) -> None:
        self.switch_on()
        out = start(self.dir, {"source": "compact"}).stdout
        (row,) = self.rows()
        self.assertEqual((row["kind"], row["source"], row["chars"]), ("start", "compact", len(out)))
        self.assertLessEqual(set(row), {"ts", "v", "sha", "kind", "source", "chars"})

    def test_a_start_without_a_usable_source_is_unknown(self) -> None:
        self.switch_on()
        start(self.dir)
        start(self.dir, {"source": "/some/path or text"})
        self.assertEqual([r["source"] for r in self.rows()], ["unknown", "unknown"])

    def test_telemetry_off_writes_no_row(self) -> None:
        out = start(self.dir, {"source": "startup"})
        self.assertEqual((out.returncode, self.rows()), (0, []), out.stderr)
        self.assertIn("sdlc verbs:", out.stdout)

    def test_unwritable_data_changes_nothing(self) -> None:
        plain = start(self.dir, {"source": "resume"})
        self.switch_on()
        (self.data / "usage.jsonl").mkdir()  # a folder where the log goes: every write fails
        out = start(self.dir, {"source": "resume"})
        self.assertEqual((out.returncode, without_drift(out.stdout), out.stderr), (0, without_drift(plain.stdout), plain.stderr))


if __name__ == "__main__":
    unittest.main()
