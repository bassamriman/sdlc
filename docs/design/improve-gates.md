# improve-gates: hooks and gates

Items 1, 18, 6 (gate part), 16 and 17 of `resources/proposal-2026-12-05.md`.

## Flow: guard.py judges a Bash command

```mermaid
sequenceDiagram
    participant H as Claude Code (PreToolUse)
    participant G as guard.py
    H->>G: {tool_input.command}
    G->>G: RELEVANT? (git|gh) else allow
    G->>G: COMMIT / PUSH / BRANCH_DELETE / PR_ACTION (GIT prefix with VALUE)
    Note over G: VALUE = one char or one quoted run per repetition:<br/>linear, no nested quantifier (was exponential on git -C long-path)
    G-->>H: exit 2 (commit blocked) / ask / deny / allow
    Note over G,H: crash or timeout blocks (fail closed)
```

## Flow: isolate.py judges a git command in a fleet agent

```mermaid
flowchart LR
    C[segment] --> W{GIT_WRITE verb?}
    W -- no --> N[no git target]
    W -- yes --> R{git_read_only?}
    R -- "branch: no name or a list flag, no write flag; worktree list" --> N
    R -- otherwise --> T["target = -C / --git-dir / --work-tree, else cwd"]
    T --> O{outside workspace?} -- yes --> A[ask]
```

`checkout-index` no longer matches `checkout` (verb must end at a non-word, non-dash character).

## State: the review gate (`review`: off | require)

```mermaid
sequenceDiagram
    participant R as /sdlc:review
    participant S as state.py (.sdlc/state.json)
    participant G as guard.py
    R->>S: reviewed -> reviewed_head = git rev-parse HEAD
    Note over G: gh pr create, gates.review == require
    G->>S: load reviewed_head
    alt reviewed_head == HEAD
        G-->>G: fall through to the pr gate (ask or auto)
    else missing, stale (new commit), unreadable
        G-->>G: deny (fail closed)
    end
```

Default `off`; a fleet sets `review=require` in fleet.json `gates`; a misspelled value tightens to `require`. `gh pr merge` is not gated by review.

## Flow: check.py

GREEN now also prints `commit record template: <plugin>/skills/check/references/record.md`, so the record format is read before
the first commit rather than learned from the commit gate's denial. The generic pack lints with
`git diff --check && git diff --cached --check`: an empty repo is green, a whitespace error, staged or not, is red.

## Pitfalls

| Hazard | Where | Status |
|---|---|---|
| Exponential backtracking on `git -C <long path>` hit the 30 s hook timeout and blocked the command | scripts/guard.py:16 | fixed, verified (200-char path judged under 0.1 s) |
| `git branch -a`, `--show-current`, `worktree list`, `checkout-index` judged as writes, prompting for reads outside the workspace | scripts/isolate.py:47 | fixed, verified |
| An unknown `git branch` flag combination (e.g. `-av`) is still judged a write | scripts/isolate.py git_read_only | deferred: fails closed by design |
| PR opened on unreviewed work | scripts/guard.py review_missing | fixed, verified, when the epic sets review=require |
| Fixes applied after the review and committed before `state.py reviewed` are themselves unreviewed | skills/review/SKILL.md | deferred: the record is taken after the fixes so the gate does not loop |
| Record format learned only from a denied commit | scripts/check.py main | fixed, verified |
| Generic pack had every command null, so check was red in any unknown repo | stacks/generic.json | fixed, verified; green now means no whitespace errors, nothing more |
| `git diff --check` alone misses staged changes | stacks/generic.json | fixed, verified (cached diff checked too) |
| Review gate bypassed by `gh pr new`, `gh -R x pr create`, `env gh`, `--head other`, `cd` or a HEAD-moving git verb in the same command, and by an unborn HEAD echoing the literal `HEAD` | scripts/guard.py review_missing, scripts/state.py head_sha | fixed, verified (wrap review) |
| Read-only exemption fooled by a `#` comment, an option value (`--format -v`), `-v`/`-a` with a name, or a second git after `&`, newline or `$(` | scripts/isolate.py git_read_only, segment_targets | fixed, verified (wrap review) |
| An agent can write `reviewed_head` itself (`state.py reviewed`) without reviewing | scripts/state.py | deferred: same self-attestation as `mark-checked`; raised with the orchestrator |
| Wrap commits after the review, so the first `gh pr create` is denied | skills/wrap/SKILL.md step 7 | fixed: wrap records the review after its last commit |
| prlink.py matched only `gh pr create`, and a quoted `echo` of it | scripts/prlink.py | fixed, verified: shares guard.PR_ACTION |
