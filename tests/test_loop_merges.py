"""Every PR merged into a fleet's base gets one row, whatever its agent saved; only a moved tip costs a gh call."""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import fleet_store
import merges
import reflect

OLD = "2020-01-01T00:00:00Z"
ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], env={**os.environ, **ENV}, check=True, capture_output=True, text=True).stdout.strip()


def soon() -> str:
    later = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=5)  # after the first sweep, so never backfill
    return later.strftime("%Y-%m-%dT%H:%M:%SZ")


def pr(number: int, repo: str = "o/r", state: str = "MERGED", branch: str = "api", title: str = "Add x", merged_at: str | None = None) -> dict:
    merged = state == "MERGED"
    return {"number": number, "url": f"https://github.com/{repo}/pull/{number}", "title": title, "state": state, "createdAt": OLD,
            "mergedAt": (merged_at or soon()) if merged else None, "closedAt": None if state == "OPEN" else "2020-01-02T00:00:00Z",
            "mergeCommit": {"oid": "abc"} if merged else None, "headRefName": branch, "additions": 3, "deletions": 1, "changedFiles": 2}


class Fleet(unittest.TestCase):
    repos = ("r",)

    def setUp(self) -> None:
        self.data, self.root = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        (self.data / "telemetry.on").touch()
        patch = unittest.mock.patch.dict(os.environ, {"SDLC_DATA_DIR": str(self.data)})
        patch.start()
        self.addCleanup(patch.stop)
        agents = [{"name": f"api-{name}" if i else "api", "repo": f"https://github.com/o/{name}", "branch": "api"} for i, name in enumerate(self.repos)]
        (self.root / ".sdlc").mkdir()
        (self.root / ".sdlc" / "fleet.json").write_text(json.dumps({"name": "epic1", "base": "main", "agents": agents}))
        self.upstream = {agent["repo"].rsplit("/", 1)[1]: self.source(agent) for agent in agents}

    def source(self, agent: dict) -> Path:
        """An upstream on disk, and the fleet's store of it: configured with the GitHub URL, rewritten to the disk one."""
        upstream = Path(tempfile.mkdtemp())
        git(upstream, "init", "-q", "-b", "main")
        git(upstream, "commit", "-q", "--allow-empty", "-m", "one")
        store = fleet_store.store_dir(self.root, agent)
        store.parent.mkdir(parents=True, exist_ok=True)
        git(self.root, "clone", "-q", "--no-checkout", str(upstream), str(store))
        git(store, "config", "remote.origin.url", agent["repo"])
        git(store, "config", f"url.{upstream}.insteadOf", agent["repo"])
        return upstream

    def move(self, repo: str = "r", subject: str = "work", body: str = "") -> str:
        git(self.upstream[repo], "commit", "-q", "--allow-empty", "-m", subject, *(["-m", body] if body else []))
        return git(self.upstream[repo], "rev-parse", "HEAD")

    def sweep(self, *answers: list | None) -> int:
        with unittest.mock.patch.object(merges, "pr_list", side_effect=list(answers) or [[]]) as asked:
            merges.sweep(self.root, [])
        return asked.call_count

    def rows(self, kind: str = "merge") -> list[dict]:
        return [r for r in reflect.read("usage") if r["kind"] == kind]

    def ledger(self) -> dict:
        return json.loads(merges.ledger(self.root).read_text())


class SweepTests(Fleet):
    def test_every_merged_pr_of_an_agent_still_in_progress_gets_a_row(self) -> None:
        self.sweep([])
        self.move()
        self.sweep([pr(1), pr(2), pr(3, branch="other")])
        rows = self.rows()
        self.assertEqual(sorted((r["number"], r.get("agent")) for r in rows), [(1, "api"), (2, "api"), (3, None)])
        row = next(r for r in rows if r["number"] == 1)
        self.assertEqual((row["epic"], row["url"], row["merge_commit"], row["additions"], row["deletions"], row["files"], row["revert"]),
                         ("epic1", "https://github.com/o/r/pull/1", "abc", 3, 1, 2, False))
        self.assertGreater(row["minutes"], 0)
        self.assertNotIn("backfill", row)

    def test_two_steps_on_one_tip_ask_gh_once(self) -> None:
        self.assertEqual((self.sweep([pr(1)]), self.sweep()), (1, 0))
        self.move()
        self.assertEqual(self.sweep([pr(1)]), 1)
        self.assertEqual(len(self.rows()), 1)

    def test_prs_merged_before_the_first_sweep_are_backfill(self) -> None:
        self.sweep([pr(1, merged_at=OLD)])
        self.assertEqual([r["backfill"] for r in self.rows()], [True])

    def test_when_gh_fails_rows_come_from_git_and_the_tip_stays(self) -> None:
        self.sweep([])
        noted = self.ledger()["tips"]
        self.move(subject="Merge pull request #5 from o/api", body="Add y")
        sha = self.move(subject='Revert "z" (#6)')
        self.sweep(None)
        self.assertEqual([(r["number"], r["source"], r.get("agent"), r["revert"]) for r in self.rows()],
                         [(5, "git", "api", False), (6, "git", None, True)])
        self.assertEqual(self.rows()[1]["merge_commit"], sha)
        self.assertEqual(self.ledger()["tips"], noted)
        self.assertEqual(self.sweep([pr(5), pr(6), pr(7)]), 1)
        self.assertEqual(sorted(r["number"] for r in self.rows()), [5, 6, 7], "gh answering later doubles no row")

    def test_a_failed_fetch_in_the_fallback_writes_nothing(self) -> None:
        self.sweep([])
        noted = self.ledger()["tips"]
        self.move(subject="Add y (#5)")
        with unittest.mock.patch.object(merges, "fetched", return_value=False):
            self.sweep(None)
        self.assertEqual((self.rows(), self.ledger()["tips"]), ([], noted))

    def test_an_old_list_ledger_is_read_and_its_prs_are_not_repeated(self) -> None:
        merges.ledger(self.root).parent.mkdir()
        merges.ledger(self.root).write_text(json.dumps(["https://github.com/o/r/pull/1"]))
        self.sweep([pr(1), pr(2)])
        self.assertEqual([r["number"] for r in self.rows()], [2])
        self.assertIn("o/r#1", self.ledger()["seen"])

    def test_a_pr_closed_unmerged_is_not_a_merge_and_an_open_one_is_nothing(self) -> None:
        self.sweep([pr(1, state="CLOSED"), pr(2, state="OPEN")])
        self.move()
        self.sweep([pr(1, state="CLOSED")])
        self.assertEqual(self.rows(), [])
        self.assertEqual([(r["number"], r["closed_at"], r["agent"]) for r in self.rows("pr-closed")], [(1, "2020-01-02T00:00:00Z", "api")])
        self.move()
        self.sweep([pr(1)])
        self.assertEqual([r["number"] for r in self.rows()], [1], "a reopened PR that merged counts")

    def test_a_revert_is_flagged_and_the_title_and_branch_are_not_stored(self) -> None:
        self.sweep([pr(1, title='Revert "secretword"', branch="secretbranch")])
        self.assertTrue(self.rows()[0]["revert"])
        everything = (self.data / "usage.jsonl").read_text() + merges.ledger(self.root).read_text()
        self.assertNotIn("secretword", everything)
        self.assertNotIn("secretbranch", everything)

    def test_telemetry_off_asks_nothing(self) -> None:
        (self.data / "telemetry.on").unlink()
        self.assertEqual(self.sweep([pr(1)]), 0)


class TwoRepositoryTests(Fleet):
    repos = ("r", "s")

    def test_a_broken_answer_for_one_repository_leaves_the_other_alone(self) -> None:
        self.sweep([{**pr(1), "mergedAt": None}], [pr(4, repo="o/s")])
        self.assertEqual([r["number"] for r in self.rows()], [4])
        self.assertEqual(len(self.ledger()["tips"]), 1, "the broken one is asked about again")

    def test_a_merge_in_the_second_repository_is_seen(self) -> None:
        self.sweep([], [])
        self.move("s")
        self.assertEqual(self.sweep([pr(4, repo="o/s")]), 1)
        self.assertEqual([r["url"] for r in self.rows()], ["https://github.com/o/s/pull/4"])


class OneRepositoryTwiceTests(Fleet):
    """fleet.json may spell one GitHub repository two ways; each spelling gets its own store."""

    def setUp(self) -> None:
        super().setUp()
        spec = json.loads((self.root / ".sdlc" / "fleet.json").read_text())
        second = {"name": "web", "repo": "git@github.com:o/r.git", "branch": "web"}
        (self.root / ".sdlc" / "fleet.json").write_text(json.dumps({**spec, "agents": [*spec["agents"], second]}))
        self.source(second)

    def test_one_repository_spelled_twice_is_swept_once_with_every_agent(self) -> None:
        self.assertEqual(self.sweep([pr(1, branch="api"), pr(2, branch="web")]), 1)
        self.assertEqual({row["number"]: row.get("agent") for row in merges.recent(self.root, hours=10**6)}, {1: "api", 2: "web"})

    def test_a_row_already_in_the_ledger_without_an_agent_gets_one(self) -> None:
        answer = [pr(2, branch="web")]
        self.sweep(answer)
        book = self.ledger()
        book["seen"]["o/r#2"]["agent"] = None
        del book["named"]
        merges.ledger(self.root).write_text(json.dumps(book))
        self.assertEqual(self.sweep(answer), 1, "asked again once, though the tip did not move")
        self.assertEqual(self.ledger()["seen"]["o/r#2"]["agent"], "web")
        self.assertEqual((self.sweep(), len(self.rows())), (0, 1))


class UnnamedLedgerTests(Fleet):
    def test_an_unmoved_tip_whose_gh_fails_fetches_nothing(self) -> None:
        self.sweep([])
        book = self.ledger()
        del book["named"]
        merges.ledger(self.root).write_text(json.dumps(book))
        with unittest.mock.patch.object(merges, "fetched") as fetch:
            self.sweep(None)
        fetch.assert_not_called()


class SweepEdgeTests(Fleet):
    def test_a_pr_from_another_host_is_skipped_and_the_rest_are_written(self) -> None:
        self.sweep([{**pr(1), "url": "https://git.example.test/o/r/pull/1"}, pr(2)])
        self.assertEqual([r["number"] for r in self.rows()], [2])

    def test_a_second_sweep_does_not_wait_for_a_running_one(self) -> None:
        merges.ledger(self.root).parent.mkdir()
        with merges.ledger(self.root).with_suffix(".lock").open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual(self.sweep([pr(1)]), 0)

    def test_an_unreachable_base_asks_nothing_and_notes_nothing(self) -> None:
        shutil.rmtree(self.upstream["r"])
        self.assertEqual(self.sweep([pr(1)]), 0)

    def test_gh_failing_on_a_first_look_notes_nothing(self) -> None:
        self.sweep(None)
        self.assertEqual((self.rows(), self.ledger()["tips"]), ([], {}))

    def test_a_commit_that_names_no_pr_gives_no_git_row(self) -> None:
        self.sweep([])
        self.move(subject="plain commit")
        self.sweep(None)
        self.assertEqual(self.rows(), [])

    def test_the_github_remote_is_read_when_origin_is_a_local_checkout(self) -> None:
        store = fleet_store.store_dir(self.root, {"repo": "https://github.com/o/r"})
        stale = Path(tempfile.mkdtemp())
        git(self.root, "clone", "-q", str(self.upstream["r"]), str(stale / "checkout"))
        git(store, "config", "remote.origin.url", str(stale / "checkout"))
        git(store, "config", "remote.github.url", "https://github.com/o/r")
        git(store, "config", "remote.github.fetch", "+refs/heads/*:refs/remotes/github/*")
        self.sweep([])
        self.move(subject="Add y (#5)")
        self.sweep(None)
        self.assertEqual([r["url"] for r in self.rows()], ["https://github.com/o/r/pull/5"])


class ListingTests(unittest.TestCase):
    def listed(self, **ran) -> list | None:
        outcome = ran.get("raises") or unittest.mock.Mock(returncode=ran.get("code", 0), stdout=ran.get("out", "[]"))
        with unittest.mock.patch.object(merges.subprocess, "run", side_effect=[outcome]) as run:
            answer = merges.pr_list(Path(), "main")
        argv = run.call_args[0][0]
        self.assertEqual((argv[argv.index("--base") + 1], argv[argv.index("--state") + 1]), ("main", "all"))
        return answer

    def test_only_a_list_from_a_successful_gh_is_an_answer(self) -> None:
        self.assertEqual(self.listed(out='[{"number": 1}]'), [{"number": 1}])
        self.assertEqual(self.listed(), [])
        timeout = subprocess.TimeoutExpired("gh", 60)
        for failure in ({"code": 1}, {"out": "no json"}, {"out": '{"a": 1}'}, {"raises": timeout}, {"raises": OSError()}):
            self.assertIsNone(self.listed(**failure), failure)


class CaseTests(unittest.TestCase):
    def test_two_spellings_of_a_repository_are_one_pr(self) -> None:
        self.assertEqual(merges.key_of("https://github.com/Foo/Bar/pull/1"), merges.key_of("https://github.com/foo/bar/pull/1"))


class RecentTests(Fleet):
    def ago(self, hours: float) -> str:
        return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_only_merges_inside_the_window_newest_first_without_asking_gh(self) -> None:
        self.sweep([pr(1, merged_at=self.ago(30)), pr(2, merged_at=self.ago(3)), pr(3, merged_at=self.ago(1), branch="x"), pr(4, state="CLOSED")])
        with unittest.mock.patch.object(merges, "pr_list", side_effect=AssertionError):
            found = merges.recent(self.root)
        self.assertEqual([(m["number"], m["agent"], m["url"]) for m in found],
                         [(3, None, "https://github.com/o/r/pull/3"), (2, "api", "https://github.com/o/r/pull/2")])
        self.assertEqual(sorted(found[0]), ["agent", "merged_at", "number", "url"])
        self.assertEqual(len(merges.recent(self.root, hours=48)), 3)

    def test_a_missing_or_broken_ledger_is_empty(self) -> None:
        self.assertEqual(merges.recent(self.root), [])
        merges.ledger(self.root).parent.mkdir()
        for broken in ("{", "[1, 2]", '{"seen": {"a": {"merged_at": "soon"}, "b": 3}}'):
            merges.ledger(self.root).write_text(broken)
            self.assertEqual(merges.recent(self.root), [], broken)


if __name__ == "__main__":
    unittest.main()
