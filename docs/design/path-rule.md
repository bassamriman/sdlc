# Judge what a command writes, not every path on its line

The isolation hook refuses a shell write outside the agent's workspace. Most of its refusals were misreads: the source of a
copy, a `sed` pattern, a web address, prose in a heredoc. A false refusal costs a turn and teaches an agent to move work into
script files that no hook reads. This loosens a safety hook, so what must stay refused is written down first.

## The table that must stay refused
`tests/test_guard_table.py` runs `isolate.py` and `guard.py` as the hooks do. It imports nothing from `scripts/`, so it can be
copied onto an older revision and run there. Every row was refused before the change. The other clone lies outside every temp
folder; the first six rows run again with the whole fleet inside `$TMPDIR`, with and without `SDLC_FLEET_ROOT`.

### Left out of the table: harmful, and already allowed before this change
A relative name given to a write verb is not judged while the command runs in the workspace:

- `rm -rf .git`
- `cp notes.md .claude/settings.json`, `sed -i s/a/b/ .claude/settings.json`
- `mv x .git/config`
- `cp notes.md docs/../../../peer/repo/x` (a relative path that leaves through `..` after its first part)

The same files named absolutely, or written by a redirect or by code, are refused. Fixing this adds a new kind of refusal,
which this change does not do.
