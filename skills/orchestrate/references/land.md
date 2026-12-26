# fleet.py land

`fleet.py land <PR url>` tests a pull request as the base would look after the merge, and writes a verdict. It merges nothing.
It relies on the step time limit of `check.py` (`timeout_s`, 1800 seconds when unset), so a hung test ends as red. Do not use a
copy of the plugin without it on a real PR: there a hung test holds the check slot and `land` for ever.

## What it does
- Takes only a PR of a repository in `fleet.json`. Merges its head into the base branch of GitHub, in a scratch tree.
- Runs the steps of the BASE's `sdlc.check.json` there: its `land` list when it has one, else `check`. Then the perf gate.
- Removes every `SDLC_*` variable while they run, with a scratch `SDLC_DATA_DIR`.
- Writes `<root>/orchestrator/land/<repo>-<n>.json`, the steps' output beside it in `.log`, and one usage row.

## Waiting
A land goes before every waiting check; lands go among themselves in the order they were asked for. A running check is never
stopped. While it waits, `land` prints `WAIT:` lines at once and then every minute: who holds the slots (or that another land of
the repository runs) and its place in the queue. `START:` says it has its turn. The report ends the wait with
`waited <time>, tested <time>`; the verdict and its usage row hold both as seconds (`waited`, `testing`). Read the output as it
comes: a silent `land` is running its steps, whose output is in the `.log`.

## Exit codes
| Code | Meaning | What to do |
|---|---|---|
| 0 | Green, no hold; the last line is the merge command. Settling: merged as tested. | Run that command alone, then `land` again. |
| 1 | Red, or a conflict. Settling: the base moved, or nobody tested what merged. | Send the agent one bus message with the lines `land` printed. After a merge, check the base as it is now. |
| 2 | It could not run: bad URL, `gh` silent, the branch moved, a tool or dependency is missing. | Read the line it printed, fix that, run it again. There is no green verdict. |
| 3 | Held (with the steps' verdict), or the base has no `sdlc.check.json`. | The owner merges it, or adds the definition. Tell them why. |

## A held pull request is the owner's
It is a draft, changes `sdlc.check.json`, or deletes, renames or replaces a test file. The steps ran all the same: report their
verdict with the reason. Do not merge it yourself. Only a PR into the fleet's `base` is judged; any other gets exit 2.

## Dependencies
Install them once in `<root>/orchestrator/land/<repo>` (for example `npm ci` there) after the first run says a step could not start.
`node_modules`, `.venv`, `venv` and the stack's dependency folders stay between runs; every other file of the last run is removed.
Install again when a lockfile changes.

## What land does not stop
- A `gh pr merge` typed inside a script file, or a merge made on GitHub, still goes through. Only a branch rule on GitHub closes that.
- Nothing requires a green verdict before a merge.
- A PR can weaken what a step runs without touching `sdlc.check.json`: a script, a Makefile, a lint or test config. Read its diff
  of those. Test files are those in a `test`, `tests` or `__tests__` folder, or named `test_*`, `*_test.*`, `*.test.*`, `*.spec.*`.
- A PR that changes a lockfile is tested against what is installed, until you install again.
- A PR can be retargeted on GitHub after its verdict; settling then says the base moved.
- The steps run the PR's own code with your user's permissions. It could change files outside its tree, verdicts included.
  Read a PR from an author you do not trust before running `land` on it.
