"""A fleet the owner trusted stays trusted when its storage changes. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from test_store_worktree import Hermetic, clone_of, make_fleet

import fleet  # noqa: E402
import fleet_migrate  # noqa: E402
import trust  # noqa: E402
from test_store_reap import no_sessions  # noqa: E402


class Trust(Hermetic):
    def setUp(self) -> None:
        super().setUp()
        self.config = Path(tempfile.mkdtemp())
        patched = unittest.mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.config)})
        patched.start()
        self.addCleanup(patched.stop)

    def owner_trusts(self, root: Path) -> None:
        trust.mark([root / "orchestrator"])  # as trust --run does
        trust.marker(root).write_text(json.dumps({"trusted_at": 1}))

    def test_a_new_store_is_marked_and_its_worktrees_read_as_trusted(self) -> None:
        root = make_fleet(names=("a",))
        self.assertFalse(trust.is_trusted(clone_of(root, "a")))
        self.owner_trusts(root)
        spec = json.loads((root / ".sdlc" / "fleet.json").read_text())
        spec["agents"].append({**spec["agents"][0], "name": "b", "branch": "feat-b"})
        (root / "fleet.json").write_text(json.dumps(spec))
        self.assertEqual(fleet.init(root / "fleet.json")["agents"]["b"], "cloned")
        self.assertTrue(trust.is_trusted(clone_of(root, "b")))
        self.assertTrue(trust.is_trusted(clone_of(root, "a")), "one store, one trust")

    def test_a_migrated_store_is_marked_when_the_owner_trusted_the_fleet(self) -> None:
        root = make_fleet(workspace="clone")
        self.owner_trusts(root)
        with no_sessions():
            fleet_migrate.migrate(root, run=True)
        self.assertTrue((clone_of(root, "a") / ".git").is_file())
        self.assertTrue(trust.is_trusted(clone_of(root, "a")))

    def test_an_untrusted_fleet_is_never_marked_by_a_migration(self) -> None:
        root = make_fleet(workspace="clone")
        with no_sessions():
            fleet_migrate.migrate(root, run=True)
        self.assertFalse(trust.is_trusted(clone_of(root, "a")))


if __name__ == "__main__":
    unittest.main()
