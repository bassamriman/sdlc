"""isolate.py: read-only git forms are not writes; every real git write is still caught. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import isolate  # noqa: E402

OUTSIDE = "/elsewhere/repo"


class GitReadOnly(unittest.TestCase):
    def targets(self, rest: str) -> list[str]:
        return isolate.segment_targets(f"git -C {OUTSIDE} {rest}", "/work")

    def test_read_only_forms_write_nothing(self) -> None:
        for rest in ("branch", "branch -a", "branch -r", "branch -l", "branch -v", "branch -vv", "branch --list 'f*'",
                     "branch --show-current", "branch --contains HEAD", "branch --merged main", "branch --no-merged main",
                     "branch -a --list x", "worktree list", "worktree list --porcelain", "checkout-index -a --prefix=x/"):
            self.assertEqual(self.targets(rest), [], rest)

    def test_writes_are_still_caught(self) -> None:
        for rest in ("branch new", "branch -d old", "branch -D old", "branch -a -d old", "branch -m a b", "branch --delete x",
                     "branch -f x HEAD", "branch -u origin/x", "branch --set-upstream-to=origin/x", "branch --list -D x",
                     "worktree add ../w", "worktree remove w", "worktree prune", "worktree", "checkout main", "checkout -b x",
                     "switch x", "merge x", "reset --hard", "rebase main", "commit -m x", "push", "cherry-pick abc", "apply p", "am p"):
            self.assertEqual(self.targets(rest), [OUTSIDE], rest)

    def test_bypasses_found_in_review_are_writes(self) -> None:
        for rest in ("branch newb # --list", "branch --format -v newb", "branch -v newb", "branch -a newb", "branch --sort x newb",
                     "worktree list & git -C /elsewhere/repo reset --hard", "branch --list\ngit -C /elsewhere/repo reset --hard",
                     "branch --show-current $(git -C /elsewhere/repo reset --hard)"):
            self.assertIn(OUTSIDE, self.targets(rest), rest)

    def test_bare_git_write_targets_the_cwd(self) -> None:
        self.assertEqual(isolate.segment_targets("git branch new", "/work"), ["/work"])
        self.assertEqual(isolate.segment_targets("git branch --show-current", "/work"), [])


if __name__ == "__main__":
    unittest.main()
