# Judge what a command writes, not every path on its line

The isolation hook refuses a shell write outside the agent's workspace. Most of its refusals were misreads: the source of a
copy, a `sed` pattern, a web address, prose in a heredoc. A false refusal costs a turn and teaches an agent to move work into
script files that no hook reads. This loosens a safety hook, so what must stay refused is written down first.

## The table that must stay refused
`tests/test_guard_table.py` runs `isolate.py` and `guard.py` as the hooks do. It imports nothing from `scripts/`, so it can be
copied onto an older revision and run there. Every row was refused before the change. The other clone lies outside every temp
folder; the first six rows run again with the whole fleet inside `$TMPDIR`, with and without `SDLC_FLEET_ROOT`.

### Known gaps, harmful and already allowed before this change
A relative name given to a write verb is not judged while the command runs in the workspace, so some writes to protected
files, or out of the workspace through `..`, get through when they are spelled that way. The same files named absolutely, or
written by a redirect or by code, are refused. Closing this is a new kind of refusal and is left to a later change.

## What a write verb writes
```mermaid
flowchart TD
  S[simple command starting with a write verb] --> N[drop comment, inputs, duplicated streams, redirects]
  N --> L{shell syntax left, or a shape not known?}
  L -- yes --> W[judge every path in the segment, as before]
  L -- no --> V{verb}
  V -- tee mv rm mkdir touch truncate --> A[judge every word]
  V -- cp rsync install --> D[judge the last operand]
  V -- sed perl chmod chown --> F[judge every operand after the script or mode]
  V -- ln --> W
```
A narrowing needs the shape to be read with certainty, because every doubt answers as before:

- only listed options of `cp`, `rsync` and `install`, so none takes a value, writes elsewhere or removes a source
- `ln`, `cp -l` and `cp -s` are not narrowed: a link lets a later write reach the source
- a `sed` or `perl` script that could write or run something itself keeps the whole segment
- a relative destination that climbs back through `..` or goes through a link keeps the whole segment
- words that arrive at run time (`xargs`, `find -exec`, a bare variable) keep the whole segment
