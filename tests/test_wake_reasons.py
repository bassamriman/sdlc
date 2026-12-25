"""The fleet speaks only when there is something to say, and the owner's notices arrive. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import fleet_delivery
import fleet_single
import fleet_wakes
import notify
from test_fleet_slices import bus, clone_dir, fleet, fleetpatch, make_root

PR = "https://github.com/o/api/pull/7"


def setUpModule() -> None:
    """Rows written by wakes go to a scratch folder, never the developer's log."""
    scratch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": tempfile.mkdtemp()})
    scratch.start()
    unittest.addModuleCleanup(scratch.stop)


def two_agents(*, web_needs_api: bool, api: str = "done", web: str = "blocked") -> Path:
    root = make_root()
    spec = json.loads((root / ".sdlc" / "fleet.json").read_text())
    needs = [{"on": "api", "phase": "merge"}] if web_needs_api else []
    spec["agents"].append({"name": "web", "repo": "git@github.com:o/web.git", "branch": "w", "depends": needs})
    (root / ".sdlc" / "fleet.json").write_text(json.dumps(spec))
    (clone_dir(root, "api") / "context.md").write_text(f"**Status**: {api}\n**PR**: {PR}\n")
    (clone_dir(root, "web") / "context.md").write_text(f"**Status**: {web}\n")
    return root


class MergeDependencies(unittest.TestCase):
    def reasons(self, root: Path) -> list[str]:
        with fleetpatch.patch("merged_on_github", return_value=False):
            running = fleet.waves(root)["running"]
            return fleet.wake_reasons(root, next(e for e in running if e["name"] == "web"))

    def test_a_blocked_agent_without_merge_dependencies_gets_no_reason(self) -> None:
        self.assertEqual(self.reasons(two_agents(web_needs_api=False)), [])

    def test_ten_steps_of_a_fleet_without_dependencies_send_no_dependency_prompt(self) -> None:
        root = two_agents(web_needs_api=False)
        with fleetpatch.patch("session_state", return_value="idle"), fleetpatch.patch("wake_now", return_value=False) as woke:
            for _ in range(10):
                fleet.wake_waiting(root, fleet.waves(root), run=True)
        said = [r["text"] for r in bus.all_messages(root)] + [c.args[2] for c in woke.call_args_list]
        self.assertEqual([t for t in said if "dependencies landed" in t or "may land" in t], [])

    def test_a_landed_dependency_gives_one_reason_that_is_posted_once(self) -> None:
        root = two_agents(web_needs_api=True)
        found = self.reasons(root)
        self.assertEqual(fleet_wakes.keys_of(found), [f"deps:{PR}"])
        self.assertEqual(found[0], f"your merge dependencies landed ({PR}): /sdlc:rebase, /sdlc:check, then follow the merge rule in your brief")
        with fleetpatch.patch("session_state", return_value="idle"), fleetpatch.patch("wake_now", return_value=False):
            for _ in range(10):
                fleet.wake_waiting(root, fleet.waves(root), run=True)
                bus.inbox(root, "web")
        self.assertEqual([r["text"].count("merge dependencies landed") for r in bus.all_messages(root) if r["to"] == "web"], [1])

    def test_a_dependency_that_has_not_landed_gives_none(self) -> None:
        self.assertEqual(self.reasons(two_agents(web_needs_api=True, api="pr-open")), [])


GO_ON = "Then continue your brief and /sdlc:save."
QUIET = "Save only if your status changed."


class Endings(unittest.TestCase):
    """A wake that gives the agent nothing to report must not ask it to save again."""

    def both(self, root: Path, state: str) -> tuple[list[str], list[str]]:
        """(the resume texts, the texts posted on the bus) of one step over a running agent."""
        running = {"running": [{"name": "api", "status": state, "cannot_land_until": []}]}
        with fleetpatch.patch("session_state", return_value="idle"), fleetpatch.patch("wake_now", return_value=False) as woke:
            fleet.wake_waiting(root, running, run=True)
        return [c.args[2] for c in woke.call_args_list], [r["text"] for r in bus.all_messages(root) if r["from"] == "orchestrator" and r["text"].startswith("Fleet:")]

    def test_a_stopped_session_is_told_to_continue_and_save(self) -> None:
        resumed, posted = self.both(make_root(), "in-progress")
        self.assertTrue(resumed[0].endswith(GO_ON), resumed)
        self.assertTrue(posted[0].endswith(GO_ON), posted)

    def test_an_opened_gate_is_told_to_continue_and_save(self) -> None:
        self.assertTrue(fleet_delivery.ending([fleet_wakes.Reason("r", "gate:push:abc")]) == GO_ON)

    def test_unread_messages_ask_for_no_save(self) -> None:
        root = make_root()
        bus.send((root, bus.ORCHESTRATOR), "api", "hi")
        resumed, _ = self.both(root, "pr-open")
        self.assertTrue(resumed[0].endswith(QUIET), resumed)

    def test_a_landed_branch_is_posted_with_no_extra_save(self) -> None:
        root = make_root()
        with fleetpatch.patch("landed", return_value=True):
            resumed, posted = self.both(root, "pr-open")
        self.assertTrue(resumed[0].endswith(QUIET) and posted[0].endswith(QUIET), (resumed, posted))

    def test_the_wake_the_bus_sends_ends_the_same_way(self) -> None:
        root = make_root()
        with unittest.mock.patch.dict(os.environ, {"SDLC_FLEET_ROOT": str(root), "SDLC_AGENT_NAME": "orchestrator"}), \
                unittest.mock.patch.object(bus.subprocess, "Popen") as popen:
            bus.wake_recipient("api")
        text = popen.call_args.args[0][4]
        self.assertTrue(text.startswith("Fleet:") and text.endswith(QUIET), text)

    def test_the_orchestrator_wake_after_a_report_is_one_command(self) -> None:
        with fleetpatch.patch("session_state", return_value="idle"), unittest.mock.patch.object(notify.subprocess, "Popen") as popen:
            notify.wake_orchestrator(make_root())
        self.assertIn("Fleet: an agent reported; run fleet.py orchestrate --run.", popen.call_args.args[0])

    def test_a_moved_base_is_information_not_an_order(self) -> None:
        root = make_root()
        (root / bus.ORCHESTRATOR).mkdir()
        (root / bus.ORCHESTRATOR / "base.sha").write_text("a" * 40)
        with fleetpatch.patch("base_sha", return_value="b" * 40):
            fleet.base_moved(root, fleet.load_fleet(root), run=True)
        self.assertEqual(bus.pending(root, "api")[0]["text"],
                         f"base main moved to {'b' * 12}. For information: act only on a rebase order addressed to you (/sdlc:rebase).")


class Looking(unittest.TestCase):
    """A dry run or the owner's own terminal reads the fleet without changing what its sessions see."""

    def step(self, *, run: bool, me: str | None) -> tuple[Path, dict]:
        root = make_root()
        (root / bus.ORCHESTRATOR).mkdir()
        (root / bus.ORCHESTRATOR / "base.sha").write_text("a" * 40)
        bus.send((root, "api"), bus.ORCHESTRATOR, "status done")
        env = {"SDLC_AGENT_NAME": me} if me else {}
        with unittest.mock.patch.dict(os.environ, env), fleetpatch.patch("waves", return_value={"ready": [], "running": [], "done": []}), \
                fleetpatch.patch("base_sha", return_value="b" * 40), fleetpatch.patch("prune", return_value={}), \
                fleetpatch.patch("sync"), fleetpatch.patch("one_each"), fleetpatch.patch("start_watch"), fleetpatch.patch("log_merges"):
            if not me:
                os.environ.pop("SDLC_AGENT_NAME", None)
            return root, fleet.orchestrate(root, run=run)

    def left(self, root: Path) -> tuple[int, str]:
        return bus.unread_count(root, bus.ORCHESTRATOR), (root / bus.ORCHESTRATOR / "base.sha").read_text()

    def test_a_dry_run_leaves_the_mail_unread_and_the_base_unrecorded(self) -> None:
        root, result = self.step(run=False, me=bus.ORCHESTRATOR)
        self.assertEqual((self.left(root), len(result["messages"]), result["base_moved_to"]), ((1, "a" * 40), 1, "b" * 40))

    def test_the_owners_shell_leaves_the_mail_unread(self) -> None:
        for run, me in ((False, None), (True, None), (True, "api")):
            root, result = self.step(run=run, me=me)
            self.assertEqual((bus.unread_count(root, bus.ORCHESTRATOR), len(result["messages"])), (1, 1), (run, me))

    def test_the_orchestrators_own_real_step_marks_its_mail_read(self) -> None:
        root = self.step(run=True, me=bus.ORCHESTRATOR)[0]
        self.assertEqual(self.left(root), (0, "b" * 40))


class OwnerNotices(unittest.TestCase):
    """A notice reaches the orchestrator's bus once; one about the orchestrator's own session stays off it."""

    def setUp(self) -> None:
        self.root = make_root()
        quiet = unittest.mock.patch.object(fleet.shutil, "which", return_value=None)  # no real desktop notification
        quiet.start()
        self.addCleanup(quiet.stop)

    def log(self) -> str:
        return (self.root / bus.ORCHESTRATOR / "stalls.log").read_text()

    def callers(self, name: str) -> dict:
        row = {"sessionId": "c" * 36, "id": "c" * 8, "name": f"sdlc/epic/{name}", "status": "waiting", "waitingFor": "permission"}

        def stall() -> None:
            with fleetpatch.patch("quiet_seconds", return_value=fleet.STALL_SECONDS + 1), fleetpatch.patch("active", return_value=["api"]):
                fleet.stall_alarms(self.root, [row])

        return {"waited": stall,
                "cannot be reached": lambda: fleet_wakes.tell_unreachable(self.root, name, ["unread:1"]),
                "more than one live session": lambda: fleet_single.tell_duplicate(self.root, name, "d" * 8, [{"sessionId": "e" * 8}], set()),
                "forked a copy": lambda: fleet_delivery.tell_forked(self.root, name)}

    def test_a_notice_about_an_agent_reaches_the_orchestrators_bus(self) -> None:
        for said, tell in self.callers("api").items():
            tell()
            self.assertIn(said, bus.pending(self.root, bus.ORCHESTRATOR)[-1]["text"])
            self.assertIn(said, self.log())

    def test_a_notice_about_the_orchestrator_is_logged_and_wakes_nobody(self) -> None:
        for said, tell in self.callers(bus.ORCHESTRATOR).items():
            tell()
            self.assertIn(said, self.log())
            self.assertEqual(bus.unread_count(self.root, bus.ORCHESTRATOR), 0, said)

    def refuse(self, gate: str, me: str) -> list[str]:
        env = {"SDLC_FLEET_ROOT": str(self.root), "SDLC_AGENT_NAME": me, "SDLC_AGENT_WORKSPACE": str(self.root / me)}
        with unittest.mock.patch.dict(os.environ, env), unittest.mock.patch.object(notify, "wake_orchestrator"):
            notify.gate_blocked(gate, "git push origin f")
        return [r["text"] for r in bus.pending(self.root, bus.ORCHESTRATOR)]

    def test_one_refused_action_leaves_one_message(self) -> None:
        said = self.refuse("push", "api")
        self.assertEqual(len(said), 1, said)
        self.assertIn("set gates.push to auto", said[0])
        self.assertIn(said[0], self.log())

    def test_the_orchestrators_own_refusal_is_only_logged(self) -> None:
        self.assertEqual(self.refuse("push", bus.ORCHESTRATOR), [])
        self.assertIn("push gate", self.log())

    def test_a_trust_refusal_names_what_only_the_owner_can_do(self) -> None:
        said = self.refuse("trust", "api")[0]
        self.assertNotIn("to auto", said)
        self.assertIn("Only the owner can grant trust", said)
        self.assertIn("fleet.py trust --run", said)


class Pruning(unittest.TestCase):
    """A step nobody watches removes a session only when the cleanup gate says it may."""

    def step(self, gates: dict) -> tuple[list, dict]:
        root = make_root(gates)
        with fleetpatch.patch("waves", return_value={"ready": [], "running": [], "done": []}), fleetpatch.patch("base_sha", return_value=None), \
                fleetpatch.patch("prune_victims", return_value=["aaaaaaaa"]), fleetpatch.patch("sync"), fleetpatch.patch("one_each"), \
                fleetpatch.patch("start_watch"), fleetpatch.patch("log_merges"), \
                unittest.mock.patch.object(fleet.subprocess, "run", return_value=unittest.mock.Mock(returncode=0, stdout="", stderr="")) as ran:
            result = fleet.orchestrate(root, run=True)
        return [c.args[0] for c in ran.call_args_list if list(c.args[0][:2]) in (["claude", "stop"], ["claude", "rm"])], result

    def test_an_ask_gate_stops_nothing_and_reports_what_it_would_remove(self) -> None:
        ran, result = self.step({"cleanup": "ask"})
        self.assertEqual((ran, result.get("would_prune")), ([], ["aaaaaaaa"]))

    def test_an_auto_gate_removes_the_stray_session(self) -> None:
        ran, result = self.step({"cleanup": "auto"})
        self.assertEqual((ran, result.get("pruned")), ([["claude", "stop", "aaaaaaaa"], ["claude", "rm", "aaaaaaaa"]], ["aaaaaaaa"]))


if __name__ == "__main__":
    unittest.main()
