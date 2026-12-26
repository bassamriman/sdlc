"""Was a merge followed by a fix: the design record's Repairs line, the lines a merge changed, and the figure mission shows."""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import fixtures
import followups
import merges
import mission
import reflect
import test_loop_merges as loop

NOW = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
SLUG = "o/r"


def ago(days: float) -> dt.datetime:
    return NOW - dt.timedelta(days=days)


def soon(seconds: int) -> str:
    return (NOW + dt.timedelta(seconds=600 + seconds)).isoformat()


def url(number: int) -> str:
    return f"https://github.com/{SLUG}/pull/{number}"


class Repo:
    """A repository whose merges are dated in the past, and what gh would say of each."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.merges = folder, {}
        self.git("init", "-q", "-b", "main")
        self.commit({"README.md": "x\n"}, ago(40), "one")

    def git(self, *args: str, when: dt.datetime | None = None) -> str:
        dated = {"GIT_AUTHOR_DATE": when.isoformat(), "GIT_COMMITTER_DATE": when.isoformat()} if when else {}
        return subprocess.run(["git", "-C", str(self.folder), *args], env={**os.environ, **loop.ENV, **dated},
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files: dict, when: dt.datetime, subject: str) -> str:
        for path, text in files.items():
            target = self.folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text) if text is not None else target.unlink()
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", subject, when=when)
        return self.git("rev-parse", "HEAD")

    def pr(self, number: int, files: dict | list, days: float, *, squash: bool = False, opened: float | None = None) -> followups.Merge:
        when = ago(days)
        if squash:
            assert isinstance(files, dict)
            sha = self.commit(files, when, f"work (#{number})")
        else:
            self.git("checkout", "-q", "-b", f"b{number}")
            for i, step in enumerate(files if isinstance(files, list) else [files]):
                self.commit(step, when - dt.timedelta(minutes=30 - i), f"work {number}.{i}")
            self.git("checkout", "-q", "main")
            self.git("merge", "-q", "--no-ff", "-m", f"Merge pull request #{number} from o/b{number}", f"b{number}", when=when)
            sha = self.git("rev-parse", "HEAD")
        made = followups.Merge(number, sha, url(number), when, ago(days + 0.01 if opened is None else opened))
        self.merges[number] = made
        return made

    def read(self, number: int) -> dict:
        with unittest.mock.patch.multiple(followups, BUDGET_SECONDS=60, LINES_SECONDS=60):
            return followups.reading(self.folder, self.merges[number], self.merges)


class Built(unittest.TestCase):
    def repo(self) -> Repo:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return Repo(Path(folder.name))


def record(line: str) -> dict:
    return {"docs/design/api.md": f"# api\n\n{line}\n"}


def numbers(entries: list | None) -> list | None:
    return None if entries is None else [int(r["url"].rsplit("/", 1)[1]) for r in entries]


class DeclaredTests(Built):
    def declared(self, line: str, **kwargs) -> tuple:
        repo = self.repo()
        repo.pr(1, {"a.py": "a = 1\n"}, 9)
        repo.pr(2, {"b.py": "b = 1\n"}, 8)
        repo.pr(3, record(line), 2, **kwargs)
        found = repo.read(3)
        return numbers(found["repairs"]), found["unreadable"]

    def test_numbers_hashes_and_links_read_the_same(self) -> None:
        self.assertEqual(self.declared(f"Repairs: #2, {url(1)}"), ([1, 2], []))
        self.assertEqual(self.declared("Repairs: 1 2"), ([1, 2], []))

    def test_none_is_not_the_same_as_no_line(self) -> None:
        self.assertEqual(self.declared("Repairs: none"), ([], []))
        self.assertEqual(self.declared("nothing said"), (None, []))

    def test_a_squash_merge_is_read(self) -> None:
        self.assertEqual(self.declared("Repairs: 2", squash=True), ([2], []))

    def test_what_is_not_an_earlier_merge_of_this_repository_is_unreadable(self) -> None:
        self.assertEqual(self.declared("Repairs: 1, 99, 3, https://github.com/x/y/pull/1, soon"),
                         ([1], ["99", "3", "https://github.com/x/y/pull/1", "soon"]))

    def test_a_merge_that_landed_after_this_one_was_opened_is_unreadable(self) -> None:
        self.assertEqual(self.declared("Repairs: 2", opened=8.5), ([], ["2"]))

    def test_a_huge_number_is_unreadable_and_a_long_line_is_cut(self) -> None:
        self.assertEqual(self.declared("Repairs: " + "9" * 5000)[0], [])
        self.assertEqual(len(self.declared("Repairs: " + "word " * 500)[1]), 20)

    def test_hours_are_from_the_repaired_merge_to_the_repair(self) -> None:
        repo = self.repo()
        repo.pr(1, {"a.py": "a = 1\n"}, 3)
        repo.pr(2, record("Repairs: 1"), 1)
        self.assertEqual(repo.read(2)["repairs"], [{"url": url(1), "hours": 48.0}])

    def test_only_a_record_this_merge_changed_is_read_as_it_was_merged(self) -> None:
        repo = self.repo()
        repo.pr(1, record("Repairs: none"), 9)
        repo.pr(2, {"a.py": "a = 1\n"}, 8)
        repo.pr(3, {"docs/design/other-name.md": "Repairs: 1\n"}, 7)
        repo.commit({"docs/design/other-name.md": "Repairs: 2\n"}, ago(1), "edited later")
        self.assertIsNone(repo.read(2)["repairs"])
        self.assertEqual(numbers(repo.read(3)["repairs"]), [1])


def block(name: str, value: str, rows: int = 6) -> str:
    return f"def {name}(seed):\n" + "".join(f"    {name}_step_{i} = seed + {value}{i}\n" for i in range(rows))


def history(folder: Path) -> dict:
    """One history, built once: 1 writes, 2 adds the next slice, 3 and 6 repair 1, 4 moves, 5 reformats, 7 repairs two,
    8 fixes its own line before merging, 9 is a squash, 10 touches only tests and prose."""
    repo = Repo(folder)
    old = block("ancient", "90")
    one = {name: block(name, "10") for name in ("alpha", "beta", "gamma", "delta", "epsilon")}

    def app(**changed: str) -> dict:
        parts = {**one, **changed}
        return {"scripts/app.py": "".join(parts.values())}

    repo.pr(20, {"scripts/old.py": old}, 30)
    repo.pr(1, {**app(), "tests/test_app.py": block("check", "1"), "docs/design/a.md": block("note", "1")}, 9)
    repo.pr(2, {"scripts/next.py": block("later", "20") + block("other", "21")}, 8)
    one["alpha"] = block("alpha", "30")
    repo.pr(3, app(), 7)
    moved = one.pop("beta")
    repo.pr(4, {**app(), "scripts/moved.py": moved}, 6)
    one["gamma"] = "def gamma(seed):\n" + "".join(f"    gamma_step_{i} = (seed\n        + 10{i})\n" for i in range(6))
    repo.pr(5, app(), 5)
    one["delta"] = block("delta", "40")
    repo.pr(6, app(), 4)
    one["epsilon"] = block("epsilon", "50")
    repo.pr(7, {**app(), "scripts/next.py": block("later", "51") + block("other", "21")}, 3)
    repo.pr(8, [{"scripts/own.py": block("own", "60")}, {"scripts/own.py": block("own", "61")}], 2)
    repo.pr(9, {"scripts/next.py": block("later", "51") + block("other", "70"), "scripts/old.py": block("ancient", "91")}, 1, squash=True)
    repo.pr(10, {"tests/test_app.py": block("check", "2"), "docs/design/a.md": block("note", "2")}, 0.5)
    repo.pr(11, {"scripts/small.py": "import collections\n# a comment to change\nx = 1\n", "scripts/fmt.py": "def joined(a, b):\n    return combine(a, b)\n",
                 "scripts/first.py": "keep_this_line = 1\n"}, 0.4)
    repo.pr(12, {"scripts/small.py": "import itertools\n# another comment here\nx = 2\n"}, 0.3)
    repo.pr(13, {"scripts/first.py": "keep_this_line = 1\nadded_after_it = 2\n",
                 "scripts/fmt.py": "def joined(a, b):\n    return combine(\n        a,\n        b,\n    )\n"}, 0.2)
    return repo.merges


class LinesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.folder, cls.merges = fixtures.template("after-merge-history", history)

    def candidates(self, number: int, **changed) -> list | None:
        merge = self.merges[number]._replace(**changed)
        with unittest.mock.patch.multiple(followups, BUDGET_SECONDS=60, LINES_SECONDS=60):
            return followups.reading(self.folder, merge, self.merges)["candidates"]

    def found(self, number: int) -> list:
        found = self.candidates(number)
        assert found is not None
        return [(int(c["url"].rsplit("/", 1)[1]), c["lines"]) for c in found]

    def test_a_repair_names_the_merge_and_counts_its_lines(self) -> None:
        self.assertEqual(self.found(3), [(1, 6)])

    def test_a_planned_next_slice_a_move_and_a_reformat_name_nothing(self) -> None:
        self.assertEqual([self.found(n) for n in (2, 4, 5)], [[], [], []])

    def test_two_repairs_of_one_merge_and_one_repair_of_two(self) -> None:
        self.assertEqual((self.found(6), self.found(7)), ([(1, 6)], [(1, 6), (2, 6)]))

    def test_a_repair_before_the_merge_is_not_counted(self) -> None:
        self.assertEqual(self.found(8), [])

    def test_a_squash_merge_is_read_and_lines_older_than_fourteen_days_are_not(self) -> None:
        self.assertEqual(self.found(9), [(2, 6)])

    def test_imports_comments_and_short_lines_are_not_counted(self) -> None:
        self.assertEqual(self.found(12), [])

    def test_an_added_line_elsewhere_does_not_make_a_reformat_look_rewritten(self) -> None:
        self.assertEqual(self.found(13), [])

    def test_a_merge_whose_counts_are_all_here_is_read(self) -> None:
        stat = subprocess.run(["git", "-C", str(self.folder), "diff", "--numstat", f"{self.merges[9].sha}^1", self.merges[9].sha],
                              check=True, capture_output=True, text=True).stdout.split("\n")
        added, removed = (sum(int(line.split()[i]) for line in stat if line) for i in (0, 1))
        self.assertIsNotNone(self.candidates(9, additions=added, deletions=removed))
        self.assertIsNotNone(self.candidates(3, additions=999, deletions=999))

    def test_git_not_answering_leaves_the_merge_unknown(self) -> None:
        found = followups.reading(self.folder, self.merges[3]._replace(sha="0" * 40), self.merges)
        self.assertEqual((found["repairs"], found["candidates"], "unknown" in found), (None, None, True))

    def test_tests_and_prose_are_not_code(self) -> None:
        self.assertEqual(self.found(10), [])

    def test_a_merge_that_is_not_all_here_is_unknown(self) -> None:
        self.assertIsNone(self.candidates(9, additions=40, deletions=12))

    def test_the_changed_lines_have_their_own_time(self) -> None:
        with unittest.mock.patch.object(followups, "BUDGET_SECONDS", 60), unittest.mock.patch.object(followups, "LINES_SECONDS", 0):
            found = followups.reading(self.folder, self.merges[3], self.merges)
        self.assertEqual((found["repairs"], found["candidates"], found["slow"]), (None, None, True))
        self.assertNotIn("unread_record", found)

    def test_a_reading_over_its_time_is_unknown(self) -> None:
        with unittest.mock.patch.object(followups, "BUDGET_SECONDS", 0):
            found = followups.reading(self.folder, self.merges[3], self.merges)
        self.assertEqual((found["candidates"], found["repairs"]), (None, None))
        self.assertIn("time", found["unknown"])

    def test_a_shallow_clone_is_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            subprocess.run(["git", "clone", "-q", "--depth", "2", f"file://{self.folder}", folder], check=True, capture_output=True)
            with unittest.mock.patch.object(followups, "BUDGET_SECONDS", 60):
                found = followups.reading(Path(folder), self.merges[13], self.merges)
        self.assertEqual((found["candidates"], found["unknown"]), (None, "a shallow clone"))


def merged_row(number: int, days: float) -> dict:
    return {"ts": NOW.isoformat(), "kind": "merge", "url": url(number), "merged_at": ago(days).isoformat()}


def read_row(number: int, repairs: list | None = None, candidates: list | None = None, **more) -> dict:
    """A followup row of merge `number`: repairs as [(earlier, hours)], candidates as [(earlier, hours, lines)]."""
    declared = None if repairs is None else [{"url": url(n), "hours": h} for n, h in repairs]
    found = [{"url": url(n), "hours": h, "lines": k} for n, h, k in (candidates or [])]
    return {"ts": NOW.isoformat(), "kind": "followup", "url": url(number), "repairs": declared, "unreadable": [],
            "candidates": found, **more}


def figure(rows: list, days: float | None = None) -> dict:
    return mission.followed_by_a_fix(rows, ago(days) if days else None, NOW)


class MeasureTests(unittest.TestCase):
    def test_only_merges_that_had_their_fourteen_days_are_judged_and_the_younger_are_shown_apart(self) -> None:
        rows = [merged_row(1, 30), merged_row(2, 20), merged_row(3, 2), merged_row(4, 1),
                read_row(1, []), read_row(2, []), read_row(3, [(1, 100.0)]), read_row(4, [(3, 24.0)])]
        found = figure(rows)["declared"]
        self.assertEqual((found["count"], found["of"], found["share"]), (1, 2, 0.5))
        self.assertEqual(found["too_young"], {"merges": 2, "already repaired": 1})

    def test_a_short_window_still_judges_and_names_its_two_dates(self) -> None:
        rows = [merged_row(1, 20), merged_row(2, 16), merged_row(3, 2), read_row(1, []), read_row(2, [(1, 96.0)]), read_row(3, [])]
        found = figure(rows, days=7)
        self.assertEqual((found["declared"]["count"], found["declared"]["of"]), (1, 2))
        self.assertEqual((found["from"], found["to"]), (ago(21).date().isoformat(), ago(14).date().isoformat()))

    def test_a_repair_after_fourteen_days_stays_in_the_row_and_out_of_the_count(self) -> None:
        found = figure([merged_row(1, 30), merged_row(2, 1), read_row(1, []), read_row(2, [(1, 29 * 24.0)])])["declared"]
        self.assertEqual((found["count"], found["of"]), (0, 1))

    def test_under_four_of_five_declared_is_too_few_to_judge(self) -> None:
        rows = [merged_row(n, 30 - n) for n in range(1, 7)] + [read_row(n, []) for n in (1, 2, 3, 4)] + [read_row(5), read_row(6)]
        found = figure(rows)["declared"]
        self.assertEqual((found["cover"], found["judge"]), ({"declared": 3, "merges": 5}, "too few declared to judge"))
        self.assertNotIn("judge", figure([*rows, read_row(5, [])])["declared"])

    def test_cover_counts_the_merges_that_could_have_repaired_not_the_judged_ones(self) -> None:
        judged, later = [merged_row(1, 20), merged_row(2, 19)], [merged_row(3, 10), merged_row(4, 9)]
        silent_repairers = judged + later + [read_row(1, []), read_row(2, []), read_row(3), read_row(4)]
        found = figure(silent_repairers, days=7)["declared"]
        self.assertEqual((found["cover"], found["judge"]), ({"declared": 1, "merges": 3}, "too few declared to judge"))
        silent_judged = judged + later + [read_row(1), read_row(2, []), read_row(3, [(1, 96.0)]), read_row(4, [])]
        found = figure(silent_judged, days=7)["declared"]
        self.assertEqual((found["cover"], found["share"], "judge" in found), ({"declared": 3, "merges": 3}, 0.5, False))

    def test_with_no_line_at_all_there_is_no_declared_share(self) -> None:
        found = figure([merged_row(1, 20), merged_row(2, 19), read_row(1), read_row(2)])["declared"]
        self.assertEqual((found["share"], found["judge"]), (None, "too few declared to judge"))

    def test_the_estimate_takes_five_lines_and_is_kept_apart(self) -> None:
        rows = [merged_row(1, 20), merged_row(2, 19), merged_row(3, 18), read_row(1), read_row(2),
                read_row(3, candidates=[(1, 48.0, 5), (2, 24.0, 4)])]
        found = figure(rows)
        self.assertEqual((found["estimate by rule B"]["count"], found["estimate by rule B"]["of"], found["declared"]["count"]), (1, 3, 0))

    def many(self, unread: int, **failed) -> dict:
        """30 merges a few hours apart, the first repaired by the second; `unread` of the others could not be read."""
        rows = [merged_row(n, 26 - n / 4) for n in range(1, 31)]
        rows += [read_row(n, [(1, 6.0)] if n == 2 else [], [(1, 6.0, 9)] if n == 2 else []) for n in range(1, 31 - unread)]
        rows += [{**read_row(n), "candidates": None, "unknown": "x", **failed} for n in range(31 - unread, 31)]
        return figure(rows)

    def test_one_unread_merge_takes_nothing_out_of_the_share_and_makes_the_count_a_floor(self) -> None:
        for method, failed in (("declared", {"unread_record": True}), ("estimate by rule B", {})):
            found = self.many(1, **failed)[method]
            self.assertEqual((found["count"], found["of"], found["share"], found["unread"], found["at_least"]), (1, 30, 0.03, 1, True))
        self.assertFalse(self.many(0)["estimate by rule B"]["at_least"])

    def test_over_one_in_five_possible_repairers_unread_there_is_no_share(self) -> None:
        found = self.many(7)["estimate by rule B"]
        self.assertEqual((found["count"], found["of"], found["share"], found["judge"]), (1, 30, None, "too many unread to judge"))

    def test_a_merge_without_a_line_whose_lines_could_not_be_read_hides_no_declared_repair(self) -> None:
        self.assertEqual(self.many(1)["declared"]["unread"], 0)

    def test_a_later_unknown_row_does_not_erase_what_was_read(self) -> None:
        rows = [merged_row(1, 30), merged_row(2, 25), read_row(1, []), read_row(2, [(1, 24.0)]),
                {**read_row(2), "candidates": None, "unknown": "x"}]
        self.assertEqual(figure(rows)["declared"]["count"], 1)

    def test_none_declared_while_lines_say_otherwise_is_one_figure(self) -> None:
        rows = [merged_row(1, 20), merged_row(2, 19), read_row(1, []), read_row(2, [], candidates=[(1, 24.0, 1)])]
        self.assertEqual(figure(rows)["declared"]["none declared, lines say otherwise"], 1)

    def test_the_period_before_is_shown_for_the_estimate_and_for_declared_only_when_both_are_declared(self) -> None:
        now = [merged_row(3, 16), read_row(3, [])]
        before = [merged_row(1, 60), merged_row(2, 59), read_row(1), read_row(2, candidates=[(1, 24.0, 9)])]
        found = figure(now + before, days=30)
        self.assertEqual(found["estimate by rule B"]["previous"], {"count": 1, "of": 2, "share": 0.5, "unread": 0, "at_least": False})
        self.assertEqual(found["declared"]["previous"], "not compared until both periods are declared")
        declared = [merged_row(1, 60), merged_row(2, 59), read_row(1, []), read_row(2, [(1, 24.0)])]
        self.assertEqual(figure(now + declared, days=30)["declared"]["previous"], {"count": 1, "of": 2, "share": 0.5, "unread": 0, "at_least": False})

    def test_history_is_marked(self) -> None:
        rows = [merged_row(1, 20), merged_row(2, 19), read_row(1, [], history=True), read_row(2, [])]
        self.assertEqual(figure(rows)["read_as_history"], 1)


class ShownTests(unittest.TestCase):
    def test_mission_shows_it_and_reflect_compares_with_the_period_before(self) -> None:
        rows = [merged_row(3, 16), read_row(3, [])]
        older = [merged_row(1, 60), merged_row(2, 59), read_row(1, []), read_row(2, [(1, 24.0)])]
        self.assertEqual(mission.mission(rows)["followed_by_a_fix"]["declared"]["of"], 1)
        shown = reflect.summary(rows, [], since=ago(30), merge_rows=rows + older)["mission"]
        self.assertEqual(shown["followed_by_a_fix"]["declared"]["previous"], {"count": 1, "of": 2, "share": 0.5, "unread": 0, "at_least": False})
        self.assertEqual(shown["merged_prs"], 1)


class ReflectWindowTests(unittest.TestCase):
    def test_reflect_reads_back_over_both_periods_and_their_fourteen_days(self) -> None:
        with unittest.mock.patch.object(reflect, "read", return_value=[merged_row(1, 1)]) as read, \
                unittest.mock.patch.object(reflect, "hook_latency", return_value={}), \
                unittest.mock.patch.object(reflect, "events"), unittest.mock.patch.object(sys, "argv", ["reflect.py", "--days", "7"]), \
                unittest.mock.patch.object(reflect, "summary", return_value={}) as summed:
            unittest.mock.patch("builtins.print").start()
            self.addCleanup(unittest.mock.patch.stopall)
            reflect.main()
        self.assertIn(unittest.mock.call("usage", 28), read.call_args_list)
        self.assertEqual(summed.call_args.kwargs["merge_rows"], [merged_row(1, 1)])


class HistoryTests(loop.Fleet):
    def history(self) -> list:
        return sorted((r["url"].rsplit("/", 1)[1], r["history"]) for r in self.rows("followup"))

    def test_merges_known_before_are_read_once_and_marked(self) -> None:
        self.sweep([loop.pr(1, merged_at=loop.OLD)])
        self.move()
        self.sweep([loop.pr(1, merged_at=loop.OLD), loop.pr(2)])
        self.assertEqual(self.history(), [("1", True), ("2", False)])

    def test_a_merge_recorded_before_there_were_followup_rows_is_history(self) -> None:
        merges.ledger(self.root).parent.mkdir(exist_ok=True)
        known = {"url": url(1), "number": 1, "merged_at": loop.soon(), "agent": "api"}
        merges.ledger(self.root).write_text(json.dumps({"tips": {}, "seen": {"o/r#1": known}, "named": {}}))
        self.sweep([loop.pr(1)])
        self.assertEqual(self.history(), [("1", True)])

    def test_what_does_not_fit_in_one_sweep_is_read_when_the_base_next_moves(self) -> None:
        with unittest.mock.patch.object(merges, "READ_SECONDS", -1):
            self.sweep([loop.pr(1)])
        self.assertEqual(self.history(), [])
        self.move()
        self.sweep([loop.pr(1)])
        self.assertEqual(len(self.history()), 1)


class SweepReadingTests(loop.Fleet):
    def merge_upstream(self, number: int, line: str) -> str:
        upstream = self.upstream["r"]
        (upstream / "docs" / "design").mkdir(parents=True, exist_ok=True)
        loop.git(upstream, "checkout", "-q", "-b", f"b{number}")
        (upstream / "docs" / "design" / f"b{number}.md").write_text(line + "\n")
        loop.git(upstream, "add", "-A")
        loop.git(upstream, "commit", "-q", "-m", "work")
        loop.git(upstream, "checkout", "-q", "main")
        loop.git(upstream, "merge", "-q", "--no-ff", "-m", f"Merge pull request #{number} from o/api", f"b{number}")
        return loop.git(upstream, "rev-parse", "HEAD")

    def listed(self, number: int, sha: str) -> dict:
        return {**loop.pr(number), "mergeCommit": {"oid": sha}, "createdAt": soon(30), "mergedAt": soon(number * 60), "additions": None}

    def two_merges(self) -> list:
        self.sweep([])
        first, second = self.merge_upstream(1, "Repairs: none"), self.merge_upstream(2, "Repairs: 1")
        return [self.listed(1, first), {**self.listed(2, second), "createdAt": soon(90)}]

    def read(self) -> dict:
        return {r["url"].rsplit("/", 1)[1]: (numbers(r["repairs"]), "unknown" in r) for r in self.rows("followup")}

    def test_a_sweep_fetches_the_merge_commits_and_reads_them(self) -> None:
        self.sweep(self.two_merges())
        self.assertEqual(self.read(), {"1": ([], False), "2": ([1], False)})

    def test_a_failed_fetch_leaves_the_merges_for_the_next_move(self) -> None:
        answer = self.two_merges()
        with unittest.mock.patch.object(merges, "fetched", return_value=False):
            self.sweep(answer)
        self.assertEqual(self.read(), {})
        self.move()
        self.sweep(answer)
        self.assertEqual(sorted(self.read()), ["1", "2"])

    def test_rows_from_git_are_read_when_gh_answers(self) -> None:
        answer = self.two_merges()
        self.sweep(None)
        self.assertEqual((len(self.rows()), self.read()), (2, {}))
        self.sweep(answer)
        self.assertEqual(self.read(), {"1": ([], False), "2": ([1], False)})

    def test_the_ledger_is_stored_as_each_merge_is_read(self) -> None:
        answer = self.two_merges()
        real = followups.reading

        def second_one_dies(repo, merge, known):
            if self.rows("followup"):
                raise KeyboardInterrupt
            return real(repo, merge, known)

        with unittest.mock.patch.object(followups, "reading", second_one_dies), self.assertRaises(KeyboardInterrupt):
            self.sweep(answer)
        self.assertEqual(sum(1 for e in self.ledger()["seen"].values() if e.get("read")), 1)


class SweepBudgetTests(loop.Fleet):
    def test_a_slow_listing_does_not_use_up_the_time_for_reading(self) -> None:
        clock = [0.0]

        def slow_listing(repo, base):
            clock[0] += 100
            return [loop.pr(1)]

        with unittest.mock.patch.object(merges.time, "monotonic", lambda: clock[0]), \
                unittest.mock.patch.object(merges, "pr_list", slow_listing):
            merges.sweep(self.root, [])
        self.assertEqual(len(self.rows("followup")), 1)


class SlowReadingTests(loop.Fleet):
    def test_a_reading_out_of_time_is_tried_once_more_and_then_recorded_unknown(self) -> None:
        with unittest.mock.patch.object(followups, "BUDGET_SECONDS", 0), unittest.mock.patch.object(followups, "present", return_value={"abc"}):
            self.sweep([loop.pr(1)])
            self.assertEqual(self.rows("followup"), [])
            self.move()
            self.sweep([loop.pr(1)])
            self.move()
            self.sweep([loop.pr(1)])
        self.assertEqual([("unknown" in r, "slow" in r) for r in self.rows("followup")], [(True, False)])


class SweepRowTests(loop.Fleet):
    def test_each_merge_gets_one_followup_row_once(self) -> None:
        self.sweep([])
        self.move()
        self.sweep([loop.pr(1)])
        self.move()
        self.sweep([loop.pr(1)])
        self.assertEqual([(r["url"], r["epic"], r["repairs"]) for r in self.rows("followup")], [(url(1), "epic1", None)])


if __name__ == "__main__":
    unittest.main()
