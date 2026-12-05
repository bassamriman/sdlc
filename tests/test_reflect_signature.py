"""record.signature and the scan slice rule. Python 3.9+."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import record  # noqa: E402


class SignatureTests(unittest.TestCase):
    def test_reflect_signature_script_basename(self) -> None:
        self.assertEqual(record.signature('python3 "/a/b/scripts/fleet.py" orchestrate x'), "fleet.py orchestrate")
        self.assertEqual(record.signature("python3 -I /a/b/reflect.py"), "reflect.py")

    def test_redirect_and_heredoc_never_a_subcommand(self) -> None:
        self.assertEqual(record.signature("python3 <<EOF\nprint(1)\nEOF"), "python3")
        self.assertEqual(record.signature("python3 2>&1"), "python3")
        self.assertEqual(record.signature("git status >out.txt"), "git status")

    def test_spaced_redirect_target_dropped_and_prefix_tools_not_interpreters(self) -> None:
        self.assertEqual(record.signature("make > build.log"), "make")
        self.assertEqual(record.signature("npm test 2> err.txt"), "npm test")
        self.assertEqual(record.signature("shellcheck hooks/x.sh"), "shellcheck")
        self.assertEqual(record.signature("nodemon app.js"), "nodemon app.js")
        self.assertEqual(record.signature("python3 -m pytest tests/a.py"), "python3 pytest")

    def test_plain_commands_unchanged(self) -> None:
        self.assertEqual(record.signature("uv run pytest -x"), "uv run")
        self.assertIsNone(record.signature("ls -la"))

    def test_no_paths_or_args_logged(self) -> None:
        sig = record.signature("python3 /secret/dir/tool.py go --token abc /etc/passwd")
        self.assertEqual(sig, "tool.py go")



class ScanRuleTests(unittest.TestCase):
    def test_reflect_scan_slice(self) -> None:
        import scan
        self.assertEqual(scan.rule_name("slice: 80 uncommitted lines in 5 files; run /sdlc:why and /sdlc:check, then commit, or split"), "slice")
        self.assertEqual(scan.rule_name("standards: TODO without a ticket id, line 3"), "TODO without a ticket id")


if __name__ == "__main__":
    unittest.main()
