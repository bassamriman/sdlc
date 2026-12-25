# A test run leaves nothing in the temporary folder

Status: slice 1.

Tests make temporary folders, and so do the programs they start. Most were never removed.

**Decision.** One folder per run, `sdlc-tests-<pid>-<random>`, set as `tempfile.tempdir` and `TMPDIR` before anything makes
a temporary folder (`scripts/test_leftovers.py`). No single test has to clean up. `tests/test_0hermetic.py`, which discovery
imports first, and `tests/fixtures.py` claim it.

| the run ends | its folder |
|---|---|
| green, red, Ctrl-C | removed at exit |
| SIGTERM | removed, then the process still dies of SIGTERM |
| killed hard | left, and removed by the next run |

**Removing another run's folder.** Only a real folder of this user whose whole name has the form above, and only when its
process is provably gone: no such process, or one that started at another time than the one written in the folder (as
`check.py` compares). No record and a living process number reads as living.

**Removal.** Links are never followed. Read-only folders are opened first. A program that still writes gets a few more
tries; what it leaves after that, the next run removes.

**Not covered.** A test file run alone that imports neither of the two modules.
