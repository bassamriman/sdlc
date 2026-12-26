# Which session is calling

Repairs: 20, 41, 44, 47

## One answer

`scripts/caller.py` says who runs a command, and on what evidence. The evidence is what a command cannot rewrite: its
parent processes, and the row `claude agents` gives the session they belong to. The `SDLC_*` variables never widen the
answer; one that disagrees loses, and the line says so.

```mermaid
flowchart TD
  start[fleet.py verb that changes something] --> claude{claude among the parents?}
  claude -->|no| carried{session variables?}
  carried -->|yes| unknown[unknown]
  carried -->|no| tty{terminal?}
  tty -->|yes| owner[owner]
  tty -->|no| unattended[unattended]
  claude -->|yes| row{outermost listed session above}
  row -->|none, asked twice| unknown
  row -->|folder in the fleet, name agrees, one session| mine[orchestrator, agent or standing]
  row -->|folder in the fleet, anything else| unknown
  row -->|folder elsewhere| other[outside session, or another fleet's]
```

A helper agent runs in its session's process, so it is that session. A process a session leaves behind has no claude
above it and still carries the session's variables: unknown.

## Who may do what

| Caller | May change |
|---|---|
| owner | everything |
| orchestrator | everything but `trust` |
| agent | `retire <its own name> --run` |
| outside session | `init` and `up`, while the fleet has no live orchestrator |
| unattended | `standing once` and `standing run` (below) |
| standing, another fleet's, unknown | nothing |

Changing verbs: `init`, `sync`, `resume`, `pause`, `standing once|run`, and with `--run` `relaunch`, `reset`, `rename`,
`wake`, `orchestrate`, `up`, `prune`, `retire`, `trust`, `launch`, `fanout`, `cleanup`, `deps`. Reads and dry
runs ask nobody, and `land` is as before.

**The exception.** A process with no claude above it, no session variables and no terminal may run `standing once` and
`standing run`, and no other verb, and only where fleet.json lists a standing agent. The reason: the launchd job that
keeps the poller running has no other proof to show. What it does is bounded by the standing agents' own budget and gates.
No variable, file or argument names a caller or switches the check off.

## Delivery and the watcher

The watcher works in its own process and passes no verb check. The two commands the plugin starts detached,
`wake --once --run` and `fanout-wake --run`, only hand over a message that is already on the bus, so anyone may run
them. A `--once` wake carries the plugin's own words, never the sender's.

## Limit

The hooks and this check are not a sandbox.

## What counts as a commit

The commit gate reads what a line runs: a commit where a command starts, one handed to another shell as a string, piped or
fed to it, or started by a wrapper, `xargs` or `find`. Quoted text is data unless a shell reads it, and so is a quoted
heredoc that is only written to a file which the rest of the line does not name.

The same reading serves the push, pull request, merge and branch delete gates: each judges the line and every command the
line hands on. A merge handed to something else is never allowed outright.

A commit is judged where it goes. The session's own folder is judged as well when a commit may hide in another shell or
a substitution, and when the line does not say for sure where a commit goes and none it shows is in the session's
repository. The line does not say for sure when it has:

- a `cd` it cannot read or follow (a variable, `cd -`, `pushd`, a folder that is not there);
- a `cd` before a commit that is not among the plain ones the line starts with (settings and comments aside), so it may not
  run: after `&&` or `||`, in a pipe, in a group or after a keyword;
- any such `cd`, wherever it stands, when the line has a loop or a function.

A `( )` group gives the folder back when it closes. Staging is told apart by repository, however its folder is spelled. A
replay gives up after 20 s and says so, inside the hook's own 30 s. The stash is also kept from the ref commands that name
it by its short form or take every log.

A session that sits in the folder of a fleet that does not exist yet may start it. The session list is asked with the
account's own home, and of a `claude` where one is usually installed before the PATH's; `CLAUDE_CONFIG_DIR` counts among
the variables a command may not set for git, gh, claude or a script of the plugin.

## Speaking in a name

`bus.py send` and `inbox`, and `fleet.py ask` and `answer`, take the name from the same evidence (`caller.name_of`).

| Caller | Speaks as |
|---|---|
| agent | itself, whatever it carries; it answers no question |
| orchestrator | the orchestrator; an answer needs the owner's words (`--said`) |
| owner's terminal | what the command carries, which can only be less than the owner; with nothing, the owner |
| outside session, no live orchestrator | the orchestrator on the bus, a session that needs `--said` for an answer |
| anything else | nothing |

When the processes or the sessions give no answer at all, `send` and `inbox` still serve a command whose name, workspace
and current folder agree, and the message carries `unproven`, which its reader sees: a message is only words, and a silent
fleet is the greater harm. A question, an answer and a changing verb stay refused.

`send` and `inbox` wait 5 s for the listing, the verbs 20 s.

The hooks of a session (`bus.py nudge`, `deliver`, notices) run inside it, so they keep reading its own variables and never
ask who is calling.
`peek` and `log` only read.

## The hooks

The hook runs inside the session, so its own variables are right; the commands it judges are not.

```mermaid
flowchart TD
  line[a command line in a fleet session] --> set{sets or unsets an SDLC_ variable?}
  set -->|yes| refused
  set -->|no| drop{clears or replaces a fleet variable for git, gh, claude or a plugin script?}
  drop -->|yes| refused
  drop -->|no| passes[judged as before]
```

The fleet's variables are `SDLC_*`, `CLAUDECODE` and `CLAUDE_CODE_SESSION_ID`. Forms: `env -i`, `env -`, `env -u`,
`env --unset=`, `exec -c`, `sudo` without `-E`, assignments before a command, `unset`, `export -n`, `declare +x`, `read`,
`for`, `printf -v`, and interpreter code that removes one and starts git, gh, claude or a plugin script. A name the line
does not spell out counts as one of them. Reading them passes, and so does a test run without them.

- **Records.** `orchestrator/decisions.json`, `decisions.lock` and `decisions.tell.lock` of the fleet root are written by
  `fleet.py ask` and `answer` only, in every session, the orchestrator's too.
- **Shared stash.** Allowed: `push` (also bare, or options only), `save` (the older push), `store`, `create`, `list`,
  `show`, and `apply` by full object id. Everything else is refused, a word the line does not spell out included, and so is
  deleting or expiring `refs/stash`.

## A commit of everything that was checked

```mermaid
sequenceDiagram
  participant G as guard
  participant T as copy of the index
  G->>G: the repository this commit goes to is green
  G->>T: replay the line's git add, -a, paths
  T-->>G: tree the commit would record
  G->>G: checked_commit_tree, or HEAD's tree? else name what is left out
```

Each commit on a line is judged by the repository it goes to (`git -C`, `cd`). A repository that was never initialised has
no gate, so a throwaway repository commits freely; a worktree of the session's own repository without `.sdlc` is judged by
the session's record. When a commit may hide in another shell or a substitution, the session's folder is judged too.
Files under `.sdlc` are never counted as left out. The refusal names only ways an agent may take. A file that appears after the check changes the tree, so the gate asks
for a new check as before.

Staging keeps the check green, and a commit of what was staged passes when that is every checked file: a checked file left
out, a design record too, is what this gate is for.

A line that stages by other means before committing (`git mv`, `reset`, `add -p`, ...) does not say what goes in: stage in
its own command first. Where the check recorded no commit tree (a file git is told to overlook, a nested repository with
changes of its own), nothing is committed until that is undone. An untracked file that git does not ignore is part of
what was checked, so it is committed with the rest, ignored, or removed before the check.

## Newly refused

- any of the forms above that ran before;
- `git stash` forms outside the list;
- a commit of some of the checked files.
