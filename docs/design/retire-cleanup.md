# retire-cleanup: design record

Problem (feedback 2026-12-08): 36 GB of `node_modules` across 52 retired clones filled the disk; `retire` kept the clone whole and `--delete-clone` refused squash-merged work.

## Slice 1: leftovers
- `clean_clone(repo, names, run)` removes untracked directories whose name is in the list (outermost only, never `.git`, never a directory with tracked files, symlinks skipped) and returns `freed_bytes`.
- List: `fleet.json "clean"` (list of names) else `CLEAN_DEFAULT`; a malformed value falls back to the default.
- `retire --run` cleans a kept clone; the plan shows `freed` before running. `prune` cleans every retired agent's clone each time (idempotent), so the orchestrate step keeps the machine tidy. Active agents are never touched.
- Rejected: deleting by `git clean -fdX` (would remove ignored files that are work, e.g. `.env`).
