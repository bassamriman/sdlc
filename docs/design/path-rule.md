# Judge what a command writes on a few exact shapes, and every path on any other line

The isolation hook refuses a shell write outside the agent's workspace. Many refusals were misreads: the source of a copy, a
`sed` pattern, a web address, prose in a heredoc. A false refusal costs a turn and teaches an agent to move work into script
files that no hook reads. This loosens a safety hook, so what must stay refused is written down first.

## The table that must stay refused
`tests/test_guard_table.py` runs `isolate.py` and `guard.py` as the hooks do. It imports nothing from `scripts/`, so it can be
copied onto an older revision and run there. Every row that expects a refusal is refused there too. The other clone lies
outside every temp folder; the first six rows run again with the whole fleet inside `$TMPDIR`, with and without
`SDLC_FLEET_ROOT`.

## The narrowed shapes
A line is narrowed only when the whole of it has one of these shapes. A word starting with `=` (which zsh turns into a
command's path) or `#` never fits one. Every other line is judged in full, as before.

```mermaid
flowchart TD
  L[command line] --> B{only space, tab and newline as blanks?}
  B -- no --> W[judge every path, as before]
  B -- yes --> S{which exact shape, after one optional cd folder?}
  S -- "one cp, rsync or install, then readers" --> D[judge the destination]
  S -- "sed -i with plain substitutions" --> F[judge the files]
  S -- "interpreter, script file, heredoc" --> N[the heredoc is input]
  S -- "readers redirecting to $TMPDIR/name" --> T[scratch, outside the fleet]
  S -- none --> W
```

1. **Copy.** `[cd <folder> &&] cp|rsync|install <listed options> <sources> <destination>`, then at most one `&&` or `|` with a
   reader (`ls cat head tail grep wc echo pwd true`).
   A copy that keeps links takes several sources only when none is a pattern, is a link or holds one, so that it cannot
   create a link and write through it. Each file copied into a folder is judged, not only the folder.
2. **Edit.** `[cd <folder> &&] sed -i '' <script> <files>`, or `-i.bak`, or `-e <script>`. The script holds only `s` or `y` with
   the delimiters `/ | # ,`, and line-number `d` or `p`. A bare `-i` needs `''` or `-e` next, because macOS `sed` takes the
   next word as the backup suffix.
3. **Script input.** `[cd <folder> &&] <interpreter> <script file> <plain words> <<WORD`, nothing before or after. With an
   unquoted word the body holds no `$`, backtick or backslash. A script inside an installed library (judged on its path as
   spelled and past links), `manage.py` and a `shell` or `console` argument keep it code.
4. **Temp folder.** A redirect to `$TMPDIR/<plain name>` on a line whose commands are all readers, only where the real path
   lies below `/var/folders/` and outside the fleet, case ignored.

Shapes 1 and 2 fall back to the full judgement when: a word or the folder names a control file or folder, in any case; a
destination or edited file is not a plain word, has no existing parent, climbs, or passes through a link; a recursive copy
lands on or above a folder that holds `.git`, `.claude` or `.sdlc`; or the line holds anything else (`;`, `||`, `&`, a
comment, `<`, a redirect other than `2>&1` and to `/dev/null`).

Apart from the shapes, a first-level name that does not exist (`/about/`, `//host`) is no longer a place, and a bare `//` in
heredoc code is a comment. A doubled slash before a real folder is still judged.

## Why it is this small
Earlier drafts narrowed many verbs on any plainly written line, first by listing what to refuse, then by listing what to
allow. Each review found more ways around them: shell syntax, option spellings, links, script contents, folder changes.
`perl`, `chmod`, `chown`, `tee`, `mv`, `rm`, `mkdir`, `touch` and `truncate` are therefore not narrowed at all.

## Known gap: relative names
A relative name given to a write verb or written by code is not judged while the command runs in the workspace, so a write to
a protected file, or through a link or `..` out of the workspace, can already get through when it is spelled that way. Some
such lines were refused before only by accident, because the one path the hook did judge was a bare `//`, a web address or a
route such as `/about/` elsewhere on the line. Those lines now pass, as the same lines without that text already did. Closing
the gap is a new kind of refusal and is left to a later change.

## What stays refused
A misread on a line of any other shape: a trailing comment, `perl` or `chmod` with a path-like pattern, `sed -i` without a
suffix, `rm` or `mkdir` in the temp folder, a heredoc fed through a wrapper such as `uv run`. A write by code whose body holds
a relative literal that climbs out (`../x`) also stays refused: which literal is written cannot be told from the text.
