# Name the true reason for a refusal, and stop calling harmless commands forgeries

A refusal that states the wrong reason costs an agent a turn, and a harmless command called a forgery teaches it to hide work
in script files that no hook reads. This loosens a safety hook, so what must stay refused is written down first, in
`tests/test_guard_table.py` (`RECORD_STAYS_REFUSED`). Every row there is refused by the old hook too.

Two known gaps of the old hook were reported to the orchestrator. They are not changed here.

## The record guard: the old reading, plus a few whole-line shapes
The old guard takes the rest of the line after an interpreter's `-c` or heredoc as code. `isolate.code_bodies` sees less (a
here-string, `uv run python -c`, `python3 -W <arg> -c`), so it does not replace that reading. Every line is read as before
unless the **whole** of it has one of these shapes.

```mermaid
flowchart TD
  L[command line] --> S{whole line is one shape?}
  S -- "bus.py send with quoted text" --> P[no forgery]
  S -- "git commit message" --> P
  S -- "python heredoc or -c that only reads or writes named files that are no record" --> P
  S -- no --> O[the old reading] --> Q{reads as a write of a record?}
  Q -- yes --> D[deny]
  Q -- no --> P
```

Each shape may start with `cd <plain folder> &&`; before Python code the folder has no `..` part.

- **Message.** A single-quoted or a double-quoted word without `$` or backtick, or a heredoc with a quoted word. Inside
  `"$(cat <<'EOF' ... )"` the body also holds no `)`: the old bash of macOS closes the substitution there and runs the rest.
- **Python.** `python3 -c <code>` or `python3 [-] <<'EOF'`. The code is parsed and every part of it must be on a list: the
  imports `json`, `re` and `pathlib.Path`, a few calls and string methods, no function, no name that stands for another one.
  Code that writes nothing stays refused when it names `mark_checked` or `record_review`.
- **What it may write.** A literal path, or a name bound once to one, in plain ASCII, that is no record by any name (link, hard
  link, `/.vol/` number), and either exists already or is a new `.md`, `.txt` or `test_*.py`. Imports come before anything
  else. Without these, code could write a module and import it, and another spelling could reach a record on the macOS disk.
  Encoding comments are refused.

This lets through an inline script that only reads a record, one that rewrites a source file whose text imports the state
module, and one that writes another file whose text mentions the fleet's config.

## Reading the review hook
A whole line of `sed -n N,Mp <plain files>` and `cat <plain files>`, joined by `&&`, `;` or `||`, piped at most into `head`,
`tail`, `wc` or `sort`, counts as a read. Every other `sed` form stays refused: `sed` has a command that runs programs.

One thing is stricter than before: `sort`'s output option is refused, in these lines and after `cat`. `sort` takes only the
flags `b d f n r u`.

## Still refused
Anything off the shapes: a message with other commands around it, a `python3` called through a wrapper, code with a loop or a
function of its own, a `$(cat <<'EOF')` message that holds a `)`.

## A refusal names its cause
Only the text changes: each case that was refused still is, with the same exit code.

```mermaid
flowchart TD
  C[git commit] --> R[missing record sections or design file]
  R --> A[missing diagram]
  A --> T[tree not the one the last green check saw]
  T --> M{any problem?}
  M -- yes --> D[one message, in this order, exit 2]
  M -- no --> P[passes]
```

The tree line is printed only when the tree was compared and differs. A commit that lacked only its design file used to be told
to run the check again.

```mermaid
flowchart TD
  G[gh pr create, review required] --> H{another branch in --head?} -- yes --> H1[say so]
  H -- no --> V{a command that moves HEAD?} -- yes --> V1[quote it]
  V -- no --> N{a review recorded?} -- no --> N1[none recorded]
  N -- yes --> S{for this HEAD?} -- no --> S1[review covered sha, HEAD is sha]
  S -- yes --> U{tree as reviewed?} -- no --> U1[uncommitted changes since]
  U -- yes --> P[passes]
```

A fleet session cannot set a variable its hooks see, so no message there tells it to set `SDLC_GATE=off`.
