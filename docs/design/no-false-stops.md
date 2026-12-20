# No false stops

Phase 2 of the round 6 plan. The isolation hook stops a fleet agent only on a real write,.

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

## Pitfalls

| Hazard | Where | Status |
|---|---|---|
| Masking hides a command another shell runs | `scripts/isolate.py` command_targets | fixed: sh/bash/zsh -c, eval, ssh, $(...) and backticks are still judged; verified by test |
| A subshell `cd` moved later targets out of sight | `scripts/isolate.py` CD | fixed: only a bare cd moves; verified by test |
| Quoted parentheses made substitutions recurse exponentially | `scripts/shellread.py` closing_paren | fixed: quote-aware, outermost only; verified by test |
| A launcher or quoted shell string not on the list hides a write | `scripts/shellread.py` AT_COMMAND, SHELL_CODE | deferred: the lists are finite; the ones review found are covered |
| Code that builds a path at run time evades the hook | `scripts/isolate.py` writes_protected | deferred: the hook reads text, it is not a sandbox; inferred |
