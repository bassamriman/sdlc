# retire-cleanup: design record

Problem (feedback 2026-12-08): 36 GB of `node_modules` across 52 retired clones filled the disk; `retire` kept the clone whole and `--delete-clone` refused squash-merged work.

## Slice 1: leftovers
- `clean_clone(repo, names, run)` removes untracked directories whose name is in the list (outermost only, never `.git`, never a directory with tracked files, symlinks skipped) and returns `freed_bytes`.
- List: `fleet.json "clean"` (list of names) else `CLEAN_DEFAULT`; a malformed value falls back to the default.
- `retire --run` cleans a kept clone; the plan shows `freed` before running. `prune` cleans every retired agent's clone each time (idempotent), so the orchestrate step keeps the machine tidy. Active agents are never touched.
- Rejected: deleting by `git clean -fdX` (would remove ignored files that are work, e.g. `.env`).

## Slice 2: work already on the base
`--delete-clone` refused any commit on no remote branch, so a squash- or rebase-merged branch (whose commits never reach a remote ref) blocked deletion.
`unpushed(repo, base)` now checks each local branch with `landed_on`:
- rebase merge: `git cherry origin/<base> <branch>` shows no `+` line (every commit has a patch-equal commit on the base);
- squash merge: every file changed since the merge-base is byte-identical on `origin/<base>`.
Fail closed: no `origin/<base>` ref, files changed on the base afterwards (multi-commit squash), or any uncommitted file keeps the refusal. Callers other than `retire` pass no base, so `reset` and the rest behave as before.
Pitfall (deferred): the check uses the local view of `origin/<base>`; the operator fetches first (documented).

## Slice 3: default check slots
Feedback 2026-12-08: load 231 on 10 cores with 9 agents. `check_slots` existed but was opt-in.
`slot_limit`: explicit key wins (invalid means 1); unset and more than 3 agents gives `max(1, cpu_count // 4)` (unknown core count gives 1); three agents or fewer stay unlimited.
Test-worker env defaults are documented in `skills/fleet/references/fleet.md`, not forced, because the right worker names depend on the repo's runner.

## Review findings (fixed)
| Finding | Fix |
|---|---|
| squash check used quoted `--name-only` paths and missed rename sources: could report landed | `-c core.quotePath=false diff -z --no-renames`, `--literal-pathspecs` (`landed_on`) |
| tracking check ignored git's exit code and failed open | `holds_work` treats any git error as work |
| "untracked" deleted real uncommitted work in `build/`, `coverage/` | only directories whose files git ignores (`ls-files --others --exclude-standard` empty) |
| descent into submodules and nested repos | directories holding a `.git` entry are skipped |
| unreadable or vanishing entries crashed retire/prune | `OSError` skipped per entry |
| self-retire cleaned a running session's clone | skipped when `SDLC_AGENT_NAME` is the agent; prune cleans it later |
Deferred: `unpushed` still reads empty git output as nothing lost, and ignores stashes and ignored files such as `.env`; unchanged from before this branch.
