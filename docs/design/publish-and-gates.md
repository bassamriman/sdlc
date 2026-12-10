# publish-and-gates: every outward action has a gate

## State: gates (ask | auto), one per outward or irreversible action

| Gate | Default | Enforced by |
|---|---|---|
| push, pr (create), message, branch_delete | ask | guard.py, isolate.py (on the agent's commands) |
| merge (`gh pr merge`) | ask (new, was under `pr`) | guard.py |
| launch, wake, retire, cleanup | auto (today's behaviour) | guard.py on `fleet.py <verb> --run` |
| clone_delete (`retire --delete-clone`) | ask | guard.py |

`"gates": "strict"` (or any non-object word) sets every gate to ask or require, even with `autopilot`. `autopilot` sets every action gate auto.

## Flow: guard.py

```mermaid
flowchart LR
    C[Bash command] --> F{fleet.py verb with --run?}
    F -- yes --> G{gate for the verb == ask?} -- yes --> A[ask]
    F -- no --> P{git push / gh pr / branch delete}
    P --> M{pr merge?} -- yes --> MG[merge gate]
    P -- create --> PG[pr gate]
```

## Pitfalls
| Hazard | Where | Status |
|---|---|---|
| Fleets with `pr=auto` and no `merge` key now ask before `gh pr merge` | gates.DEFAULTS | by design: owner asked for default ask; unattended modes deny |
| A dry run of fleet.py acts on nothing | guard.fleet_gate | not gated, verified by test |

## Flow: the merge rule reaches the agent
```mermaid
sequenceDiagram
    participant F as fleet.json gates
    participant L as fleet.launch_command
    participant A as agent
    F->>L: gates.encode -> merge=ask|auto
    L->>A: prompt "Merge rule: ..." (ask: do not merge, report pr-open; auto: gh pr merge --merge after green check + review)
    A->>A: guard.py enforces the same gate on gh pr merge
```

## Flow: a path clone gets the real remote
```mermaid
sequenceDiagram
    participant I as fleet init
    participant S as local checkout
    participant C as agent clone
    I->>C: git clone S (origin = S)
    I->>S: git remote get-url origin
    S-->>I: git@github.com:o/r.git
    I->>C: git remote add github <url> (upstream when not github.com)
    Note over I,C: launch prompt: push to remote github; none found -> origin
```
Pitfall: a checkout with no origin, or whose origin is itself, adds nothing and the prompt says origin (verified by test).

## State: allow rules in each clone's settings.local.json
```mermaid
stateDiagram-v2
    [*] --> Always: Write/Edit(.sdlc/**)
    Always --> PushRule: push=auto
    Always --> PrRule: pr=auto
    Always --> MergeRule: merge=auto
    PushRule --> Always: re-run with push=ask (rule removed, owner rules kept)
```
Pitfall: hook denials (force-push, isolation) beat allow rules, so pre-approval never loosens them (deferred: not verified against a live Claude Code permission prompt).

## Flow: trust
`fleet init` -> prints `trust_fleet` (root) then `trust_once` (each clone, orchestrator, resources). The inheritance answer is unverified (see fleet.md "Trust once per fleet"); the fallback is the per-folder list, so nothing depends on it.

## Flow: isolate.py judging a Bash command (two false alarms fixed)
```mermaid
flowchart LR
    C[command] --> H[without_heredoc_bodies: drop body of a closed heredoc, keep $() of an unquoted one] --> S[split segments] --> T[write targets] --> I{inside allowed? path + "/" prefix}
    I -- "folder itself, e.g. resources/" --> OK[allowed]
```
Before: a body line `... > /` was a write to `/`; `git -C <root>/resources ...` named the folder without its trailing slash, so it was outside. Pitfall (fixed): a heredoc with no closing line is not stripped, so it hides nothing.

## Review findings fixed (independent reviewer)
- guard.py FLEET now matches `python3 "<path>/fleet.py" ...`, any interpreter path or flags, and also gates `reset` and `rename` (the launch gate); before, the documented invocation slipped past every fleet gate.
- isolate.py drops a heredoc body only when it feeds a data sink (cat, tee, echo, printf, `-F -`, `--body-file -`) and the `<<` is outside quotes and comments; `bash <<EOF` and `python3 - <<EOF` bodies are judged as commands.
- fleet.py add_publish_remote resolves a relative origin against the checkout.
