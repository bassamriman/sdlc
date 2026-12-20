# No false stops

Phase 2 of the round 6 plan. The isolation hook stops a fleet agent only on a real write, the plugin's own saves stop prompting, and trust is asked for once per fleet.

## Flow: one Bash command through isolate.py

```mermaid
sequenceDiagram
  participant CC as Claude Code
  participant I as isolate.py
  participant S as shellread.py
  CC->>I: PreToolUse(command, cwd)
  I->>S: drop data and code heredoc bodies, mask quoted text and comments
  alt sets SDLC_* as a command (also inside sh -c)
    I-->>CC: deny
  else interpreter code writes .claude settings, .claude.json or .git/
    I-->>CC: deny, route "fleet.py sync"
  else redirect, write verb, git write or written code path outside the workspace
    I-->>CC: ask (deny when unattended)
  else
    I-->>CC: no decision
  end
  Note over I,S: a crash exits 2 (blocked)
```

## Flow: SendMessage

```mermaid
flowchart LR
  A[to] --> B{own subagent in transcript/subagents, or main from a subagent?}
  B -- yes --> P[no decision]
  B -- no --> C{peer of this epic and message gate auto?}
  C -- yes --> P
  C -- no --> Q[ask]
```

## State and flow: trust

```mermaid
stateDiagram-v2
  [*] --> Untrusted
  Untrusted --> Trusted: owner runs fleet.py trust --run (fleet sessions are refused)
  Trusted --> Trusted: init clones, plugin marks the clone in .claude.json
  Untrusted --> Untrusted: launch refused, listed as untrusted by orchestrate, owner told once
```

## API

- `fleet.py trust [--run]`: dry run prints `would_trust` and `file`; `--run` prints `trusted`. Exit 2: gate off, or .claude.json unreadable (left as it is).
- `fleet.py launch <agent> --run`: exit 3 when the clone is untrusted.
- `state.py context set <field> <value|->`: exit 2 on an unknown field or status, nothing written.
- Gate `trust`: `ask` (default) or `off`.

## Pitfalls

| Hazard | Where | Status |
|---|---|---|
| Masking hides a command another shell runs | `scripts/isolate.py` command_targets | fixed: sh/bash/zsh -c, eval, ssh, $(...) and backticks are still judged; verified by test |
| Replacing Claude Code's .claude.json | `scripts/trust.py` write_atomically | fixed: atomic replace, unparseable file never written; verified by test |
| Claude Code writes .claude.json between our read and replace | `scripts/trust.py` mark | deferred: no lock is shared with Claude Code; a lost mark shows as a launch refusal; inferred |
| A subshell `cd` moved later targets out of sight | `scripts/isolate.py` CD | fixed: only a bare cd moves; verified by test |
| Quoted parentheses made substitutions recurse exponentially | `scripts/shellread.py` closing_paren | fixed: quote-aware, outermost only; verified by test |
| A launcher or quoted shell string not on the list hides a write | `scripts/shellread.py` AT_COMMAND, SHELL_CODE | deferred: the lists are finite; the ones review found are covered |
| A session gives itself trust | `scripts/isolate.py` grants_trust, `scripts/trust.py` | fixed for the direct, shell and module routes; a hook reading text cannot close every route |
| A bare name written after a `cd` out of the workspace was no target | `scripts/isolate.py` walk | fixed: the folder is a target when a write uses a relative name, so an absolute target after a cd is no false stop; verified by test |
| `find -delete`, `find -exec rm` and the new path of `git worktree add` are not targets | `scripts/isolate.py` | deferred: not blocking in the orchestrator's review, same as main |
| An unattended session running trust hung on a prompt nobody answers | `scripts/guard.py` gate_asked | fixed: denied with the next step through ask(); verified by test |
| Code that builds a path at run time evades the hook | `scripts/isolate.py` writes_protected | deferred: the hook reads text, it is not a sandbox; inferred |
