# Auto means fully auto (round 6, phase 1)

## Where a gate comes from

Before: `SDLC_GATES`, pinned in each folder at init and launch, stale after any edit of `fleet.json`.
After:

```mermaid
flowchart LR
  H[hook] --> F{SDLC_FLEET_ROOT set and fleet.json there?}
  F -->|yes, readable| L[gates from fleet.json]
  F -->|yes, unreadable| S[strictest]
  F -->|no| E[SDLC_GATES]
```

`fleet.py sync` re-pins every clone and the orchestrator (settings env and allow rules); `orchestrate --run`, `up --run` and `wake --run` call it.
`session.py` warns when the pinned gates differ from the file.

## What a gated command gets

```mermaid
flowchart TD
  C[Bash command] --> F{bare force-push, or lease push not in the sanctioned form?}
  F -->|yes| D[deny]
  F -->|no| A{a gate it acts under is ask?}
  A -->|yes| U{fleet session in auto, dontAsk or bypass?}
  U -->|no| Q[ask: the human approves]
  U -->|yes| N[deny with the next step; tell orchestrator and owner once]
  A -->|no| O{fleet session and exactly one plain gated action, own branch, own workspace?}
  O -->|yes| Y[allow, citing fleet.json]
  O -->|no| P[no decision: Claude Code judges]
```

## Blocked on a gate

```mermaid
stateDiagram-v2
  in_progress --> blocked_gate: refused, status blocked:<gate>
  blocked_gate --> in_progress: owner opens the gate, orchestrate wakes the agent
```

`read_status` reports `status: blocked` plus `gate`. Such an agent is not woken for "merge dependencies landed".

## The one rebase push

`git push --force-with-lease=<branch>:<sha> <remote> <branch>`, alone, by an agent on its own fleet branch. Any other lease push by an agent is denied; no fleet session may
lease-push the base. When Claude Code refuses it anyway: merge the base into the branch and push fast-forward. The launch prompt, the rebase skill and `order_rebase` say the same.

## Live probe still owed

Whether a PreToolUse `allow` is honoured ahead of the auto-mode classifier is not documented, and the unit tests cannot show it. To check, in a throwaway fleet with
`"autopilot": true`: have a launched agent run `git push -u origin <branch>` as one command; confirm it runs with no prompt and no classifier refusal, then repeat with
`gh pr merge <n> --merge` on a disposable PR. If the classifier still refuses, the `permissions.allow` rules `sync` writes are the only other lever, and the refusal must be reported.

## Observed: auto mode refused the lease push (2026-12-20)

Command shape: `git push --force-with-lease=<own branch>:<old sha> origin <own branch>`, alone, after a rebase. Claude Code's auto mode refused it, category
`[Destructive or Unwanted Actions]`, although the fleet pins a `Bash(git push:*)` allow rule. The branch was updated by merging the base in and pushing fast-forward.
Epic rule since: rebase only branches not yet pushed; the skill and launch prompt change in the second PR.

## Pitfalls

| Where | Hazard | State |
|---|---|---|
| `scripts/allow.py` `actions` | an allow skips the classifier, so a loose match would approve anything chained to a push | fixed: strict whitelist, tested both ways; verified |
| `scripts/gates.py` `live` | a half-written fleet.json would fall back to looser pinned gates | fixed: unreadable is strictest; verified |
| `scripts/guard.py` `gate_asked` | `gh pr merge --delete-branch` deleted a branch under `branch_delete=ask` | fixed; verified |
| `scripts/gates.py` `live` | `fleet.json` now decides live, so a script an agent runs could rewrite it; only the isolation check on Bash writes stands in the way | deferred to agent isolate (phase 2 item 2); inferred |
| `scripts/allow.py` | allow reached another repo or remote: `~` in `-C`, any PR url, any remote, `--force` on retire | fixed in review; verified |
| `scripts/allow.py` `lease_problem` | `--force-w`, quoted or `HEAD:refs/heads/main` forms passed the lease rule | fixed: any `--fo*` flag, and no branch means no forced push; verified |
| `scripts/guard.py` `review_missing` | masking quotes hid `sh -c 'git switch x'`; `-Hother` was missed | fixed: only title and body text is masked; verified |
| `scripts/gates.py` `live` | deleting fleet.json falls back to the pinned gates (the brief asks for that fallback) | deferred: the file is now protected from agent writes; inferred |
| `scripts/guard.py` `confirmations` | a chained bare force-push under an `ask` fleet gate asks instead of denying (as before this change) | deferred: pre-existing |
| `scripts/allow.py` `fleet_actions` | any agent was approved to retire, reset or wake another | fixed: orchestrator only, plus self-retire; verified |
| `scripts/allow.py` `own_pull_request` | a bare PR number merges in whatever repo gh resolves | fixed: URL only for the orchestrator; verified |
| `scripts/fleet_launch.py` `GATED_RULES` | the pinned `Bash(git push:*)` rules still approve pushes the hook gives no decision on, the base included | deferred: predates this change; needs the owner's call (drop the rules, or deny such pushes) |
| `scripts/guard.py` `MOVES_HEAD` | `sh -c 'git switch x'`, `if git switch`, `timeout 9 git switch` hide a HEAD move from the review gate | deferred: predates this change |
| `scripts/fleet_launch.py` `replace_if_changed` | concurrent wakes rewrote settings.local.json in place, so a session could read half a file and lose its isolation | fixed: unchanged is left alone, changed is swapped in with os.replace; verified |
| hook `allow` | may not outrank the classifier | deferred: needs the live probe above; unverified |
