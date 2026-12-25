"""The isolation hook stops only real writes. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import isolate  # noqa: E402


class Hook(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.work = self.home / "agent"
        (self.work / "repo" / ".sdlc").mkdir(parents=True)
        for name in ("stack.json", "plan.md"):
            (self.work / "repo" / ".sdlc" / name).write_text("{}")

    def run_hook(self, tool: str, tool_input: dict, **event) -> str | None:
        payload = {"tool_name": tool, "tool_input": tool_input, "cwd": str(self.work / "repo"), **event}
        env = {"SDLC_AGENT_WORKSPACE": str(self.work), "SDLC_EPIC": "e", "SDLC_AGENT_NAME": "a", "SDLC_GATES": "message=ask"}
        out = io.StringIO()
        with unittest.mock.patch.dict(os.environ, env), unittest.mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                redirect_stdout(out), redirect_stderr(io.StringIO()):
            os.environ.pop("SDLC_FLEET_ROOT", None)  # a real fleet's live gates must not steer the test
            isolate.main()
        return json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] if out.getvalue() else None

    def bash(self, command: str) -> str | None:
        return self.run_hook("Bash", {"command": command})


class Incidents(Hook):
    def test_text_that_only_looks_like_a_write_gets_no_decision(self) -> None:
        for command in (
                'grep -c ">" /etc/hosts',
                "awk '$1 > 3' /etc/hosts",
                'python3 bus.py send orchestrator "please run git push; then git -C /elsewhere reset --hard"',
                'echo "a; rm -rf /etc/x"',
                "python3 - <<'EOF'\nif 2 >= 1:\n    print(open('/etc/hosts').read())\nEOF",
                "python3 -c \"print(open('/etc/hosts').read())\"",
                "node -e \"require('fs').readFileSync('/etc/hosts')\"",
                'grep -rn "git -C /elsewhere push" .',
                "ls  # later > /etc/x",
                "[[ 2 >= 1 ]] && echo ok",
                'git commit -m "SDLC_GATES=push=auto is read live"'):
            self.assertIsNone(self.bash(command), command)

    def test_real_writes_are_still_stopped(self) -> None:
        for command in (
                "echo x > /etc/x", 'echo x > "/etc/x"', 'echo "a > b" > /etc/x', 'rm "/etc/x"', '"git" -C /etc reset --hard',
                'bash -c "rm /etc/x"', "sh -lc 'echo x > /etc/x'", 'eval "rm /etc/x"', 'echo "$(rm /etc/x)"',
                "if true; then git -C /etc checkout main; fi", "sleep 1 & git -C /etc reset --hard", "find . -exec git -C /etc commit -m x {} +",
                "python3 -c \"open('/etc/x','w').write('1')\"", "python3 - <<'EOF'\nimport os\nos.remove('/etc/x')\nEOF",
                "python3 -c \"import os; os.system('rm /etc/x')\"", "bash <<'EOF'\nrm /etc/x\nEOF", "sudo rm /etc/x", "/bin/rm /etc/x"):
            self.assertEqual(self.bash(command), "ask", command)

    def test_setting_a_fleet_variable_stays_denied(self) -> None:
        for command in ("SDLC_GATES=push=auto git push", 'bash -c "SDLC_GATE=off git commit -m x"', "export SDLC_EPIC=z"):
            self.assertEqual(self.bash(command), "deny", command)


class ReviewFindings(Hook):
    def assert_stopped(self, *commands: str) -> None:
        for command in commands:
            self.assertEqual(self.bash(command), "ask", command)

    def test_a_subshell_cd_hides_no_later_target(self) -> None:
        up = "../" * 12
        self.assert_stopped(f"(cd .) && rm -rf {up}etc/x", f"(cd .) ; git -C {up}etc reset --hard", f"{{ cd .; }} && rm {up}etc/x")

    def test_git_behind_a_launcher_is_at_command_position(self) -> None:
        self.assert_stopped(*[f"{p} git -C /etc reset --hard" for p in ("xcrun", "/usr/bin/env", "caffeinate", "flock /tmp/l", "arch -arm64", "setsid")],
                            "f() { git -C /etc reset --hard; }", "case x in a) git -C /etc reset --hard;; esac")

    def test_more_ways_code_writes(self) -> None:
        self.assert_stopped("node -e \"require('fs').createWriteStream('/etc/foo').end('x')\"", "node -e \"require('fs').openSync('/etc/foo','w')\"",
                            "node -e \"require('fs').truncateSync('/etc/foo')\"", "perl -e 'unlink \"/etc/foo\"'", "perl -e 'rename \"a\", \"/etc/foo\"'",
                            "ruby -e 'File.new(\"/etc/foo\",\"w\")'", "python3 -c \"__import__('pathlib').Path('/etc/foo').open('w')\"",
                            "python3 -c \"__import__('sqlite3').connect('/etc/foo.db')\"")

    def test_more_commands_that_run_a_string(self) -> None:
        self.assert_stopped('su -c "echo x > /etc/foo"', 'watch "echo x > /etc/foo"', 'watch -n 1 "echo x > /etc/foo"',
                            'script -q -c "echo x > /etc/foo" /dev/null', 'bash -o pipefail -c "echo x > /etc/foo"',
                            'echo "$(printf \'"\')"; rm /etc/x', 'echo "$(echo ")")" && rm /etc/x')
        self.assertEqual(self.bash('su -c "export SDLC_GATES=x"'), "deny")

    def test_many_substitutions_stay_quick(self) -> None:
        command = "; ".join(f'v{i}=$(grep -c "def f{i}(" a.py)' for i in range(60))
        started = time.monotonic()
        self.assertIsNone(self.bash(command))
        self.assertLess(time.monotonic() - started, 2)

    def test_a_fleet_session_cannot_trust_folders(self) -> None:
        for command in ("python3 /p/scripts/fleet.py trust --run", "bash -c 'python3 /p/scripts/fleet.py trust --run'",
                        'env -i python3 "/p q/scripts/fleet.py" trust --run', "python3 -c \"import trust; trust.mark([])\"",
                        "python3 -c \"from trust import grant\""):
            self.assertEqual(self.bash(command), "deny", command)
        for command in ("python3 /p/scripts/fleet.py trust", 'git commit -m "document fleet.py trust --run"', "grep -rn trust.mark scripts"):
            self.assertIsNone(self.bash(command), command)


class WritesFromAnotherFolder(Hook):
    def test_a_bare_name_written_from_outside_the_workspace_is_stopped(self) -> None:
        for command in ("cd /etc && touch f", "(cd /etc; touch f)", "(cd /etc && rm f) ; ls", "cd /etc && ls > f", "if true; then cd /etc; rm f; fi",
                        "cd /etc && sh -c 'touch f'", "cd /etc && cp /tmp/a b", "cd /etc && sed -i s/a/b/ hosts", "cd /etc && mv a /tmp/a"):
            self.assertEqual(self.bash(command), "ask", command)

    def test_reading_there_or_writing_after_the_subshell_ends_passes(self) -> None:
        for command in ("cd /etc && cat hosts", "cd /etc && ls 2>/dev/null", "(cd /etc; ls) && touch f", "(cd /etc) ; echo x > f",
                        "cd . && touch f", "(cd .; touch f)", "cd /etc && cat hosts > /tmp/out 2>&1", "cd /etc && mkdir -p /tmp/build",
                        "cd /etc && cp hosts /tmp/x", "cd /etc && sed -i s/a/b/ /tmp/x", "cd /etc && chmod 755 /tmp/x"):
            self.assertIsNone(self.bash(command), command)


class StartedOutside(Hook):
    def test_a_session_already_outside_writes_a_bare_name(self) -> None:
        self.assertEqual(self.run_hook("Bash", {"command": "touch f"}, cwd="/etc"), "ask")
        self.assertIsNone(self.run_hook("Bash", {"command": "cat hosts"}, cwd="/etc"))


class ProtectedFromCode(Hook):
    def test_code_that_writes_a_protected_file_is_denied_with_the_route(self) -> None:
        for command in (
                "python3 -c \"open('.claude/settings.local.json','w').write('{}')\"",
                "python3 - <<'EOF'\nfrom pathlib import Path\n(Path('.claude') / 'settings.json').write_text('{}')\nEOF",
                "cd .claude && python3 -c \"open('settings.local.json','w').write('{}')\"",
                "node -e \"require('fs').writeFileSync('.git/config','')\"",
                "python3 -c \"import json,pathlib; (pathlib.Path.home()/'.claude.json').write_text('{}')\""):
            self.assertEqual(self.bash(command), "deny", command)

    def test_reading_one_or_writing_an_unrelated_settings_file_passes(self) -> None:
        for command in ("python3 -c \"print(open('.claude/settings.json').read())\"",
                        "python3 -c \"open('.vscode/settings.json','w').write('{}')\""):
            self.assertIsNone(self.bash(command), command)

    def test_the_reason_names_fleet_sync(self) -> None:
        self.assertIn("fleet.py sync", isolate.PROTECTED_ROUTE)


class Misreads(Hook):
    """A route in prose, a web address and a heredoc that a script reads are not writes."""

    def test_a_route_or_a_web_address_is_not_a_place(self) -> None:
        for body in ("open('a','w').write('/about/')", "open('a','w').write('see https://example.com')",
                     "open('a','w').write('//about')", "// a comment\nopen('a','w')"):
            self.assertIsNone(self.bash(f"python3 - <<'EOF'\n{body}\nEOF"), body)

    def test_a_doubled_slash_before_a_real_folder_stays_judged(self) -> None:
        for command in ("echo x > //etc/new", "rm -rf //etc", "rm -rf //"):
            self.assertEqual(self.bash(command), "ask", command)

    def test_a_heredoc_fed_to_a_script_is_data(self) -> None:
        for command in ("python3 /p/scripts/state.py context set progress - <<'EOF'\nrm -rf /etc/x\nEOF",
                        "python3 \"/p q/scripts/bus.py\" send orchestrator <<'EOF'\nopen('/etc/x','w') > /etc/y\nEOF",
                        "cd . && python3 tools/gen.py <<EOF\necho x > /etc/x\nEOF", "node build.mjs <<'EOF'\nrm /etc/x\nEOF"):
            self.assertIsNone(self.bash(command), command)

    def test_a_heredoc_on_any_other_line_stays_code(self) -> None:
        body = "<<'EOF'\nopen('/etc/x','w').write('1')\nEOF"
        for head in ("python3 -", "python3", "python3 -u x.py", "python3 -m code", "PYTHONINSPECT=1 python3 x.py", "uv run python x.py",
                     "python3 manage.py", "python3 x.py shell", "ls && python3 x.py", "python3 x.py > out"):
            self.assertEqual(self.bash(f"{head} {body}"), "ask", head)

    def test_more_around_the_heredoc_stays_code(self) -> None:
        for command in ("python3 x.py <<'EOF' | python3\nopen('/etc/x','w')\nEOF", "python3 x.py <<'EOF'\nopen('/etc/x','w')\nEOF\nls",
                        "python3 x.py <<EOF\n$(rm /etc/x)\nEOF"):
            self.assertEqual(self.bash(command), "ask", command)


@unittest.skipUnless(os.path.realpath(tempfile.gettempdir()).startswith("/private/var/folders/"), "the temp folder is not the user's own")
class OwnTempFolder(Hook):
    """A reader may redirect to a name in the user's $TMPDIR, except where it holds the fleet; this test's fleet lies inside it."""

    def test_a_redirect_there_passes(self) -> None:
        for command in ("echo hi > $TMPDIR/x", 'cat notes.md >> "$TMPDIR/x"', "ls | grep a > $TMPDIR/x 2>&1"):
            self.assertIsNone(self.bash(command), command)

    def test_the_fleet_inside_it_is_not_excused(self) -> None:
        for command in (f"echo x > {self.home}/peer", "echo x > $TMPDIR/../x", f"echo x > $TMPDIR/{self.home.name}",
                        f"echo x > $TMPDIR/{self.home.name.upper()}", f"TMPDIR={self.home}; echo x > $TMPDIR/peer",
                        "rm -rf $TMPDIR/x", "python3 x.py > $TMPDIR/x"):
            self.assertEqual(self.bash(command), "ask", command)

    def test_a_fleet_root_elsewhere_in_it_is_kept_too(self) -> None:
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        payload = {"tool_name": "Bash", "tool_input": {"command": f"echo x > {other}/x"}, "cwd": str(self.work / "repo")}
        out = io.StringIO()
        env = {"SDLC_AGENT_WORKSPACE": str(self.work), "SDLC_FLEET_ROOT": other}
        with unittest.mock.patch.dict(os.environ, env), unittest.mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                redirect_stdout(out):
            isolate.main()
        self.assertIn('"ask"', out.getvalue())

    def test_file_tools_stay_strict(self) -> None:
        with redirect_stderr(io.StringIO()):
            code = isolate.edit_decision({"file_path": f"{tempfile.gettempdir()}/x"}, [f"{self.work}/"], str(self.work))
        self.assertEqual(code, 2)


class OwnSubagents(Hook):
    def setUp(self) -> None:
        super().setUp()
        folder = self.home / "projects" / "sess-1" / "subagents"
        folder.mkdir(parents=True)
        meta = {"agentType": "general-purpose", "name": "scout", "description": "map the hooks"}
        (folder / "agent-a1234567890abcdef.meta.json").write_text(json.dumps(meta))
        self.transcript = str(self.home / "projects" / "sess-1.jsonl")

    def send(self, to: str, **event) -> str | None:
        return self.run_hook("SendMessage", {"to": to}, transcript_path=self.transcript, session_id="sess-1", **event)

    def test_own_subagents_are_not_outbound(self) -> None:
        for to in ("a1234567890abcdef", "scout"):
            self.assertIsNone(self.send(to), to)
        self.assertIsNone(self.send("main", agent_id="a1234567890abcdef"))

    def test_everyone_else_stays_gated(self) -> None:
        for to in ("sdlc/e/peer", "map the hooks", "other-session", "a0000000000000000", "main", "../x"):
            self.assertEqual(self.send(to), "ask", to)


if __name__ == "__main__":
    unittest.main()
