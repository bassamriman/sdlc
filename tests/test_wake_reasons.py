"""The fleet speaks only when there is something to say, and the owner's notices arrive. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path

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

    def test_a_landed_dependency_gives_one_reason_that_is_posted_once(self) -> None:
        root = two_agents(web_needs_api=True)
        found = self.reasons(root)
        self.assertEqual([r.key for r in found], [f"deps:{PR}"])
        self.assertEqual(found[0], f"your merge dependencies landed ({PR}): /sdlc:rebase, /sdlc:check, then follow the merge rule in your brief")
        with fleetpatch.patch("session_state", return_value="idle"), fleetpatch.patch("wake_now", return_value=False):
            for _ in range(10):
                fleet.wake_waiting(root, fleet.waves(root), run=True)
                bus.inbox(root, "web")
        self.assertEqual([r["text"].count("merge dependencies landed") for r in bus.all_messages(root) if r["to"] == "web"], [1])

    def test_a_dependency_that_has_not_landed_gives_none(self) -> None:
        self.assertEqual(self.reasons(two_agents(web_needs_api=True, api="pr-open")), [])


if __name__ == "__main__":
    unittest.main()
