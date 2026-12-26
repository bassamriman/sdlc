# A test run leaves nothing in the temporary folder

Status: done.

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

**Not covered.** A test file that imports neither of the two modules and is run as a script or with `discover -p`, or named
as `tests.<module>`. A `tests/__init__.py` would cover only the last form and makes pytest fail to collect, so there is none.

**Disk refusal.** When a launch is refused for lack of free space, it names how many folders killed runs left in the
temporary folder, on a second line: the status page recognises the refusal by its first. It removes none: that folder is
not the fleet's. When the temporary folder cannot be probed on a full disk, the refusal is given without the line.

```mermaid
flowchart TD
    A[a run starts] --> B{folders of this name form}
    B -->|process gone or number reused| C[remove]
    B -->|alive or unknown| D[keep]
    A --> E[make its own folder, set tempfile and TMPDIR]
    E -->|exit or SIGTERM| F[remove it]
    E -->|killed hard| B
```

## Pitfalls

| pitfall | where | state |
|---|---|---|
| removing a living run's folder | `scripts/test_leftovers.py` `gone` | fixed, verified with real processes |
| a forked child removing the parent's folder | `release` | fixed, verified |
| following a link out of the folder | `abandoned`, `remove` | fixed, verified |
| the added line hiding the refusal from the status page | `scripts/fleet_disk.py` `leftovers` | fixed, verified |
| no usable temporary folder on a full disk raising instead of refusing | `leftovers` | fixed, verified by simulation |
| `ps` start times that drift on some Linux systems, as `check.py` also assumes | `gone` | deferred, not tested off macOS |
| a test child hanging when a signal lands just before a blocking read | `tests/test_tidy.py` signal test, waits in short sleeps | fixed; 50 green runs under load |
| a lone test file importing neither module | tests | deferred, inferred harmless to the disk |
