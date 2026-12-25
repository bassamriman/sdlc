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

## Three smaller misreads
- A first-level name that does not exist (`/about/`, `//host`) is not a place. A doubled slash before a real folder still is.
- A shell write inside the user's own `$TMPDIR` (never the folder itself) passes, only where its real path lies below
  `/var/folders/`, only on a plain line (below) without patterns, and never for a path that lies in the fleet's folder or
  holds it. File tools stay as strict as before.
- A heredoc fed to an interpreter that was given a script file is data. Only `python` takes flags there (`-I` takes a value
  in `perl` and `ruby`). Any other flag, a backslash, a script inside an installed library, `PYTHONINSPECT`, `-` or no file
  keeps it code. So does a script that reads code (`manage.py`, a `shell` or `console` argument) or output piped onward.
  A script that runs its input under another name is not recognised.
- `sed -i ''` (macOS): the empty suffix is skipped only for the exact form with a plain script and absolute files, else the
  command is judged as writing in the folder it runs in.

A copy into a folder that already holds a link it could write through is not narrowed.

### Still refused
A write by code whose body holds a relative literal that climbs out (a link target such as `../x`) is refused: which
literal is written cannot be told from the text.

## What a write verb writes
```mermaid
flowchart TD
  S[command line with a write verb] --> P{every command on it plain and listed?}
  P -- no --> W[judge every path in the segment, as before]
  P -- yes --> N[drop comment, inputs, duplicated streams, redirects]
  N --> V{verb}
  V -- tee mv rm mkdir touch truncate --> A[judge every word]
  V -- cp rsync install --> D[judge the last operand]
  V -- sed perl chmod chown --> F[judge every operand after the script or mode]
  V -- ln --> W
```
A narrowing is an allow list, because every shape not listed answers as before.

**A plain line.** Every command on it is one of the write verbs or `ls cat head tail grep wc echo pwd true`, with no wrapper
or assignment in front. Words are written as they read: no escapes, braces, parentheses, mixed quoting or variables other
than the temp folder's; no heredoc, substitution or line continuation. Only one `cd <folder> &&` may lead. A copy that keeps
links (`cp -r/-a/-P`, `rsync`) is the only command besides that `cd`. A string handed to another shell is never narrowed.

**A narrowed verb.**

- only listed options of `cp`, `rsync` and `install`, so none takes a value, writes elsewhere or removes a source
- `ln`, `cp -l` and `cp -s` are not narrowed: a link lets a later write reach the source
- a recursive copy may not recreate a source link, nor land on a clone or a folder that holds the one it runs in
- a `sed` or `perl` script is dropped only when it is a plain substitution or deletion, which changes text and nothing else
- a relative destination stays inside the folder the command runs in
- no remote `rsync` host and no name of a settings, git or check file

Earlier drafts listed what to refuse instead. Two reviews found ways around those lists; they are now rows of the table.

### What this costs
A line that also runs anything else (a test, a build, a `for` loop) is judged as before, so some misreads remain.
