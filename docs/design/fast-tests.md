# A faster test suite that is not weaker

Status: done; the 250 s aim is not reached on a heavily loaded machine. Decision: cut what every test pays (git's launcher, git's background maintenance, rebuilt fixtures)
before touching what a test proves. No test is removed, skipped or relaxed; no script changes.

## What was measured

On main at a9a8207, Python 3.15, 10 cores, a loaded machine: 1063 tests, 508 s. Per test file, what was started, counted
in the test process and its children (git from its own trace, Python from a `sitecustomize` hook):

| file | tests | wall s | git starts | Python starts | main cause |
|---|---|---|---|---|---|
| test_fleet_land | 45 | 108 | 3783 | 1 | git run by the code under test |
| test_scripts | 79 | 53 | 571 | 344 | a new Python per hook call |
| test_webq_perf | 39 | 51 | 668 | 101 | a repository per test; 15 s of `sleep` in two tests |
| test_delete_unknown | 36 | 32 | 1024 | 1 | a fleet (origin, store, worktrees) built per test |
| test_followups | 23 | 30 | 534 | 142 | a new Python per hook call |
| test_store_reap | 14 | 22 | 737 | 1 | a fleet built per test |
| test_auto | 26 | 22 | 296 | 99 | a new Python per hook call |
| test_guard_table | 5 | 20 | 4 | 273 | a new Python per row |
| test_one_check | 37 | 17 | 190 | 88 | a new Python per hook and check |
| test_check_bounds | 28 | 15 | 110 | 44 | check runs and time limits |
| test_contracts | 6 | 14 | 159 | 91 | a new Python per command |

Two costs sit under every git start. On macOS `/usr/bin/git` is a launcher that looks the real git up each time (about
30 ms against 13 ms for the real one, the price of a second process). And every commit and fetch starts
`git maintenance`, one more process.

## What changed

- `tests/test_0hermetic.py`: the test run puts the real git first on PATH (a link in its stub folder) and turns
  background maintenance and automatic gc off through `GIT_CONFIG_COUNT`, which also reaches the tests that bring their own
  global git config. No test is about either. Tests that set their own PATH still use `/usr/bin/git`.
- `tests/fixtures.py`: `copy_of` builds a folder once per run and copies it per test, then points every file and link that
  names the template at the copy. A fleet's store folder is named by a hash of its source path, so `make_fleet` also renames
  it. `tests/test_fixtures.py` changes one copy and looks at the template and at another copy.
- Used by `make_fleet` (plain shapes only: a call that passes `deps` or other settings builds its own, so a patch around
  the call still applies) and by the repository fixtures of test_scripts, test_webq_perf and test_auto.

What a build writes outside its own folder (telemetry rows) happens once per run, not once per test; no test reads such a
row from a fixture build.

- Independent rows are judged four at a time (`tests/rows.py`; the guard table holds its own copy of the pool, so it still
  runs on any revision by itself). Every row is still a real hook process with its own input and environment, and every
  answer is asserted as before. Used in the guard table, the push refusals, the gate contracts and the no-allow list.
- Two tests slept 6 s and 9 s to see that a child of a timed step was gone. They now wait for the process itself to leave
  the table, with a child that would live 90 s, and also assert that the check did not wait for it. The killed-child test
  gives the shell 5 s to write the pid, so a starved machine does not turn it red.

## Hooks in one process: not done

Calling `guard.py` and `isolate.py` inside the test process would save the start of each Python, but answers could then
differ from the real hook (state kept between calls, a cached temp folder), and the guard table must run on any revision
without importing from `scripts/`. Running the same processes side by side gets most of the gain with none of that risk.

## Trade-off

The run differs from a real session in one way: git does no background maintenance. In return every git command in every
test, including those the scripts under test run, costs about half as much. Rows that run side by side must change nothing
another row reads; a loop whose steps build on each other stays a loop.

## Result

Full runs, one after the other on the same machine, 10 cores, load between 85 and 145 throughout:

| run | tests | seconds |
|---|---|---|
| main, Python 3.15 | 1063 | 541 |
| branch, Python 3.15 | 1066 | 270 |
| main, Python 3.9 | 1063 | 538 |
| branch, Python 3.9 | 1066 | 316 |
| branch again, alone | 1066 | 269 |
| branch, two full runs side by side | 1066 | 287 and 289 |

The aim of 250 s per run is missed by 20 to 66 s at this load. Every test id of main is still there; the three new ones prove
that copies of a fixture share nothing.

Ten faults planted in `scripts/` one at a time, in throwaway copies of main and of the branch, running the test files of the
code concerned, turn the same tests red on both: `forges_record` always false (7 red), `gate_open` always true (9), the
isolation hook allowing every path (42), check recording green after a red step (26), land green for a failed step (5),
land ignoring a moved head (1), cleanup going on when git gives no answer (6), `perf.bounded` not killing the child (5),
an unreadable `fleet.json` read as open (1), the bus losing a message (7).

## What a parallel run would bring

Measured once by hand on the branch: four processes, the test files dealt out by their measured length, each process with
its own `TMPDIR` and `SDLC_DATA_DIR`, took 84 s for the 1066 tests, all green. No test needed to run alone. A `TMPDIR` under
a `.claude` folder turns the isolation tests red, because the hooks protect such paths: a runner must use the system's temp
folder. No runner is added and the check definition is unchanged; that is the owner's decision.

## Left out

Calling hooks in the test process (see above) might save some 20 to 30 s more. It would not have closed the gap on 3.9.
