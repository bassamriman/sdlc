# fleet.py land

`fleet.py land <PR url>` tests a pull request as the base would look after the merge, and writes a verdict. It merges nothing.
Do not use it on a real PR before honest-checks has merged: until then a check step has no time limit, so a hung test holds the
check slot and `land` for ever.

## What it does
- Takes only a PR of a repository in `fleet.json`. Merges its head into the base branch of GitHub, in a scratch tree.
- Runs the steps of the BASE's `sdlc.check.json` there: its `land` list when it has one, else `check`. Then the perf gate.
- Removes every `SDLC_*` variable while they run, with a scratch `SDLC_DATA_DIR`.
- Writes `<root>/orchestrator/land/<repo>-<n>.json`, the steps' output beside it in `.log`, and one usage row.

## Exit codes
| Code | Meaning | What to do |
|---|---|---|
| 0 | Green, no hold; the last line is the merge command. Settling: merged as tested. | Run that command alone, then `land` again. |
| 1 | Red, or a conflict. Settling: the base moved, or nobody tested what merged. | Send the agent one bus message with the lines `land` printed. After a merge, check the base as it is now. |
| 2 | It could not run: bad URL, `gh` silent, the branch moved, a tool or dependency is missing. | Read the line it printed, fix that, run it again. There is no green verdict. |
| 3 | Held (with the steps' verdict), or the base has no `sdlc.check.json`. | The owner merges it, or adds the definition. Tell them why. |

## A held pull request is the owner's
It is a draft, changes `sdlc.check.json`, or deletes or renames a test file. The steps ran all the same: report their verdict with
the reason. Do not merge it yourself.

## Dependencies
Install them once in `<root>/orchestrator/land/<repo>` (for example `npm ci` there) after the first run says a step could not start.
`node_modules`, `.venv`, `venv` and the stack's dependency folders stay between runs; every other file of the last run is removed.
Install again when a lockfile changes.

## What land does not stop
- A `gh pr merge` typed inside a script file, or a merge made on GitHub, still goes through. Only a branch rule on GitHub closes that.
- Nothing requires a green verdict before a merge.
- The steps run the PR's own code with your user's permissions. It could change files outside its tree, verdicts included.
  Read a PR from an author you do not trust before running `land` on it.
