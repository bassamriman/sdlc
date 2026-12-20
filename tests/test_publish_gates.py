"""Gate audit: every outward or irreversible action has a gate; strict asks for all. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

import fleetpatch  # noqa: E402
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_0hermetic  # noqa: E402,F401  (no telemetry reaches the real home)

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import gates  # noqa: E402

ACTIONS = ("push", "pr", "merge", "message", "branch_delete", "launch", "wake", "retire", "clone_delete", "cleanup")


SCRATCH_DATA = tempfile.mkdtemp()


def guard(command: str, spec: str) -> str:
    hermetic = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}  # a fleet session's fleet.json would outrank the spec under test
    env = {**hermetic, "SDLC_DATA_DIR": SCRATCH_DATA, "SDLC_GATES": spec}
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

    def test_documented_invocations_are_gated_too(self) -> None:
        for command in ('python3 "${CLAUDE_PLUGIN_ROOT}/scripts/fleet.py" retire a --delete-clone --run',
                        "python3 -u scripts/fleet.py prune --run", "/usr/bin/python3 fleet.py launch a --run",
                        "cd /r && python3 '/p/scripts/fleet.py' wake a hi --run", "python3 scripts/fleet.py reset a --run",
                        "python3 scripts/fleet.py rename a --run"):
            self.assertEqual(guard(command, "launch=ask,wake=ask,retire=ask,clone_delete=ask,cleanup=ask"), "ask", command)
        self.assertEqual(guard("echo fleet.py retire a --run", "retire=ask"), "allow")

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


class RealRemote(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.src = self.tmp / "src"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.src)], check=True)
        subprocess.run(["git", "-C", str(self.src), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"], check=True)

    def remotes(self, repo: Path) -> dict:
        out = subprocess.run(["git", "-C", str(repo), "remote", "-v"], capture_output=True, text=True).stdout
        return {line.split()[0]: line.split()[1] for line in out.splitlines()}

    def test_path_clone_gets_the_checkouts_own_remote_named(self) -> None:
        import fleet
        subprocess.run(["git", "-C", str(self.src), "remote", "add", "origin", "git@github.com:o/r.git"], check=True)
        agent = {"name": "a", "path": str(self.src), "branch": "f"}
        (self.tmp / "a").mkdir()
        self.assertEqual(fleet.clone(self.tmp, agent, "main"), "cloned")
        remotes = self.remotes(fleet.repo_dir(self.tmp, agent))
        self.assertEqual(remotes["github"], "git@github.com:o/r.git")
        self.assertEqual(remotes["origin"], str(self.src))
        self.assertEqual(fleet.publish_remote(self.tmp, agent), ("github", "git@github.com:o/r.git"))

    def test_other_hosts_are_named_upstream_and_no_remote_means_none(self) -> None:
        import fleet
        subprocess.run(["git", "-C", str(self.src), "remote", "add", "origin", "git@gitlab.com:o/r.git"], check=True)
        agent = {"name": "a", "path": str(self.src), "branch": "f"}
        (self.tmp / "a").mkdir()
        fleet.clone(self.tmp, agent, "main")
        self.assertEqual(fleet.publish_remote(self.tmp, agent)[0], "upstream")
        bare = {"name": "b", "path": str(self.tmp / "nowhere"), "branch": "f"}
        self.assertIsNone(fleet.publish_remote(self.tmp, bare))

    def test_a_relative_origin_is_resolved_against_the_checkout(self) -> None:
        import fleet
        subprocess.run(["git", "-C", str(self.src), "remote", "add", "origin", "../upstream.git"], check=True)
        agent = {"name": "a", "path": str(self.src), "branch": "f"}
        (self.tmp / "a").mkdir()
        fleet.clone(self.tmp, agent, "main")
        self.assertEqual(fleet.publish_remote(self.tmp, agent), ("upstream", str(self.tmp / "upstream.git")))

    def test_repo_agents_and_missing_remote_add_nothing(self) -> None:
        import fleet
        self.assertIsNone(fleet.publish_remote(self.tmp, {"name": "c", "repo": "git@github.com:o/r.git", "branch": "f"}))

    def test_prompt_names_the_remote(self) -> None:
        import fleet
        from test_fleet_slices import make_root
        root = make_root()
        f = fleet.load_fleet(root)
        agent = f["agents"][0]
        with fleetpatch.patch("publish_remote", return_value=("github", "git@github.com:o/r.git")):
            text = fleet.launch_command(root, agent, f)
        self.assertIn("pushing to the remote named github", text)
        self.assertIn("git push -u github f", text)


class AllowRules(unittest.TestCase):
    def settings(self, spec):
        import fleet
        from test_fleet_slices import make_root
        root = make_root(gates=spec)
        f = fleet.load_fleet(root)
        agent = f["agents"][0]
        fleet.repo_dir(root, agent).mkdir(parents=True)
        fleet.write_settings(root, agent, f)
        return json.loads((fleet.repo_dir(root, agent) / ".claude" / "settings.local.json").read_text()), root, f, agent

    def test_sdlc_writes_are_always_allowed(self) -> None:
        allow = self.settings(None)[0]["permissions"]["allow"]
        for rule in ("Write(.sdlc/**)", "Edit(.sdlc/**)"):
            self.assertIn(rule, allow)
        self.assertFalse([r for r in allow if "git push" in r or "gh pr" in r], allow)

    def test_auto_gates_allow_their_commands_and_ask_gates_do_not(self) -> None:
        allow = self.settings({"push": "auto", "pr": "auto"})[0]["permissions"]["allow"]
        for rule in ("Bash(git push:*)", "Bash(gh pr create:*)"):
            self.assertIn(rule, allow)
        self.assertNotIn("Bash(gh pr merge:*)", allow)
        self.assertIn("Bash(gh pr merge:*)", self.settings({"merge": "auto"})[0]["permissions"]["allow"])

    def test_rerun_with_a_tighter_gate_removes_the_rule_and_keeps_the_owners(self) -> None:
        import fleet
        data, root, f, agent = self.settings({"push": "auto"})
        target = fleet.repo_dir(root, agent) / ".claude" / "settings.local.json"
        data["permissions"]["allow"].append("Bash(ls:*)")
        target.write_text(json.dumps(data))
        f["gates"] = {"push": "ask"}
        fleet.write_settings(root, agent, f)
        allow = json.loads(target.read_text())["permissions"]["allow"]
        self.assertNotIn("Bash(git push:*)", allow)
        self.assertIn("Bash(ls:*)", allow)
        self.assertEqual(len(allow), len(set(allow)))


class TrustOnce(unittest.TestCase):
    def test_init_prints_one_trust_command_for_the_fleet_root_and_keeps_the_per_clone_fallback(self) -> None:
        import fleet
        from test_fleet_slices import make_root
        root = make_root()
        with fleetpatch.patch("prepare", return_value="cloned"):
            out = fleet.init(root / ".sdlc" / "fleet.json", root)
        self.assertEqual(out["trust_fleet"], f"cd {root} && claude")
        self.assertIn(f"cd {root / 'api' / 'api'} && claude", out["trust_once"])

    def test_the_trust_answer_is_documented(self) -> None:
        text = (Path(__file__).resolve().parent.parent / "skills" / "fleet" / "references" / "fleet.md").read_text()
        self.assertIn("Trust once per fleet", text)


class IsolateFalseAlarms(unittest.TestCase):
    def setUp(self) -> None:
        import isolate
        self.isolate = isolate
        self.old = dict(os.environ)
        os.environ.update({"SDLC_AGENT_NAME": "orchestrator", "SDLC_FLEET_ROOT": "/fleet", "SDLC_AGENT_WORKSPACE": "/fleet/orchestrator"})

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self.old)

    def test_heredoc_text_is_not_a_command(self) -> None:
        for body in ("see state / flow > /", "rm -rf /etc && echo > /", "mv a /usr/lib"):
            command = f"cat <<'EOF'\n{body}\nEOF"
            self.assertEqual(self.isolate.write_targets(command, "/fleet/orchestrator"), [], body)

    def test_the_command_line_of_a_heredoc_is_still_judged(self) -> None:
        self.assertEqual(self.isolate.write_targets("cat > /etc/x <<'EOF'\nbody\nEOF", "/w"), ["/etc/x"])
        self.assertEqual(self.isolate.write_targets("cat <<EOF > /etc/x\nbody\nEOF", "/w"), ["/etc/x"])

    def test_an_unquoted_heredoc_still_runs_its_substitutions(self) -> None:
        self.assertIn("/etc/x", self.isolate.write_targets("cat <<EOF\n$(echo hi > /etc/x)\nEOF", "/w"))
        self.assertEqual(self.isolate.write_targets("cat <<'EOF'\n$(echo hi > /etc/x)\nEOF", "/w"), [])

    def test_an_unclosed_heredoc_hides_nothing(self) -> None:
        self.assertEqual(self.isolate.write_targets("echo '<<X'\ntouch /etc/y", "/w"), ["/etc/y"])

    def test_a_heredoc_fed_to_a_shell_or_interpreter_is_commands(self) -> None:
        for opener in ("bash <<'EOF'", "sh <<'EOF'", "python3 - <<'EOF'", "node <<'EOF'", "eval <<'EOF'"):
            targets = self.isolate.write_targets(f"{opener}\necho x > /etc/evil\nEOF", "/w")
            self.assertIn("/etc/evil", targets, opener)

    def test_a_heredoc_marker_inside_quotes_or_a_comment_opens_nothing(self) -> None:
        for line in ('echo "<<X"', "cat x # <<X"):
            self.assertIn("/outside/f", self.isolate.write_targets(f"{line}\ncp a /outside/f\nX", "/w"), line)

    def test_data_sinks_with_a_dash_file_drop_their_body(self) -> None:
        self.assertNotIn("/", self.isolate.write_targets("git commit -q -F - <<'EOF'\nmention > /\nEOF", "/w"))
        self.assertEqual(self.isolate.write_targets("gh pr create --body-file - <<'EOF'\nmention > /\nEOF", "/w"), [])

    def test_a_here_string_is_not_a_heredoc(self) -> None:
        self.assertEqual(self.isolate.write_targets("cat <<< word\ntouch /etc/y\nword", "/w"), ["/etc/y"])

    def test_commands_after_the_heredoc_are_judged(self) -> None:
        self.assertEqual(self.isolate.write_targets("cat <<'EOF'\nx\nEOF\ntouch /etc/y", "/w"), ["/etc/y"])

    def test_the_orchestrators_resources_folder_itself_is_inside(self) -> None:
        allowed = self.isolate.writable("/fleet/orchestrator", {})
        for target in ("/fleet/resources", "/fleet/resources/plan.md", "/fleet/orchestrator"):
            self.assertTrue(self.isolate.inside(target, allowed), target)
        self.assertFalse(self.isolate.inside("/fleet/resources-old", allowed))
        os.environ["SDLC_AGENT_NAME"] = "api"
        self.assertFalse(self.isolate.inside("/fleet/resources", self.isolate.writable("/fleet/api", {})))


if __name__ == "__main__":
    unittest.main()
