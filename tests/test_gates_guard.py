"""guard.py command matching: linear time on long values, every gate match intact. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import guard  # noqa: E402


class GuardMatching(unittest.TestCase):
    def test_long_git_c_path_is_judged_fast(self) -> None:
        path = "/" + "a" * 199
        for command in (f"git -C {path} log", f"git -C {path}", f"git -C {path} status --short"):
            start = time.monotonic()
            for pattern in (guard.COMMIT, guard.PUSH, guard.BRANCH_DELETE):
                self.assertIsNone(pattern.search(command), command)
            self.assertLess(time.monotonic() - start, 1.0, command)  # the old pattern took over 30 s at 27 characters; 1 s is a loose, CI-safe bound

    def test_long_quoted_value_is_judged_fast(self) -> None:
        start = time.monotonic()
        self.assertIsNone(guard.COMMIT.search("git -c 'x=" + "b" * 200 + " log"))
        self.assertLess(time.monotonic() - start, 1.0)

    def test_commit_matches(self) -> None:
        for command in ("git commit -m x", "git -C /tmp/repo commit -m x", "git -c user.name='A B' commit", 'git -C "/a b" commit',
                        "cd x && git commit -m y", "git --git-dir /r/.git --work-tree /r commit", "FOO=1 git commit", "git -C /x/y -c a=b commit"):
            self.assertIsNotNone(guard.COMMIT.search(command), command)
        for command in ("git commit-tree x", "echo 'git commit'", "grep 'git commit' f", "git log --grep commit"):
            self.assertIsNone(guard.COMMIT.search(command), command)

    def test_push_branch_delete_and_pr_match(self) -> None:
        for command in ("git push", "git -C /long/path/to/repo push origin x", "git push --force-with-lease"):
            self.assertIsNotNone(guard.PUSH.search(command), command)
        for command in ("git branch -D x", "git -C /p branch --delete x", "git branch -d x"):
            self.assertIsNotNone(guard.BRANCH_DELETE.search(command), command)
        for command in ("gh pr create --draft", "cd x && gh pr merge 3", "gh pr new", "gh -R o/r pr create"):
            self.assertIsNotNone(guard.PR_ACTION.search(command), command)
        self.assertIsNone(guard.BRANCH_DELETE.search("git branch -a"))
        self.assertIsNone(guard.PUSH.search("git -C /p log push"))


if __name__ == "__main__":
    unittest.main()
