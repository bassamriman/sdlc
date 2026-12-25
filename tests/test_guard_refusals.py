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
        (self.dir / "sub").mkdir()

    def answer(self, command: str) -> str:
        out = subprocess.run([sys.executable, str(SCRIPTS / "guard.py")], input=json.dumps({"cwd": str(self.dir), "tool_input": {"command": command}}),
                             cwd=self.dir, text=True, capture_output=True, env={**HERMETIC, "SDLC_DATA_DIR": self.data, "SDLC_GATES": "commit=off"}, check=False)
        self.assertEqual(out.returncode, 0, out.stderr)
        return "refused" if "check and review records" in out.stdout else "passes"

    def test_harmless_lines_pass(self) -> None:
        for command in PASSES:
            with self.subTest(command=command):
                self.assertEqual(self.answer(command), "passes")

    def test_near_misses_stay_refused(self) -> None:
        for command in REFUSED:
            with self.subTest(command=command):
                self.assertEqual(self.answer(command), "refused")


if __name__ == "__main__":
    unittest.main()
