# one-check: check green means one thing per repo

## Step verdicts (scripts/check.py)

```mermaid
flowchart TD
  C[run step command] -->|exit 0| P[pass]
  C -->|red, ratcheted, started, count <= recorded| R[ratchet: pass]
  C -->|red, ratcheted, count grew| F[fail]
  C -->|exit 126/127 or tool not found| M[missing: red, every step]
  C -->|otherwise red, or no readable count| F
```

| Pitfall | Where | State |
|---|---|---|
| A missing linter reported green | check.py run_one | fixed, verified |
| Findings quote source text that looks like "command not found" | check.py run | fixed: a ratcheted step is judged by exit code and count, inferred |
| A ratchet hides one new finding when another is fixed | check.py run | deferred: counts only, by design |

## Definition (scripts/state.py definition)

```mermaid
flowchart LR
  A{sdlc.check.json tracked at root?} -->|yes| D[the whole definition: check, commands, ratchet, count, budgets]
  A -->|no| S[.sdlc/stack.json]
  D -->|unreadable or wrong shape| X[gate stops, exit 2]
  S -->|unreadable or wrong shape| X
```

A declared step with no command is red under `sdlc.check.json`; `stack.json` keeps SKIP for a step the pack leaves empty.

## Green record (state.json) and commit gate

```mermaid
sequenceDiagram
  participant C as check.py
  participant S as .sdlc/state.json
  participant G as guard.py
  C->>S: checked_hash (tree), checked_base, checked_definition, checked_steps {step: pass, ratchet or skip}
  G->>S: on git commit
  alt tree differs, definition fingerprint differs, or no fingerprint recorded
    G-->>G: deny (run /sdlc:check)
  else
    G-->>G: allow
  end
```

The fingerprint covers only the keys that change what green means. A record written before this change has none, so one re-check is needed.

## Who may write the definition (fleet sessions only)

```mermaid
flowchart LR
  E[Edit or Write tool] --> I[isolate.py] -->|sdlc.check.json or .sdlc/stack.json| D[deny]
  B[Bash command] --> G[guard.py writes_definition] -->|redirect, tee, rm, mv, cp onto, sed -i, interpreter write| D
  N[init.py] -->|plugin code| S[stack.json]
```

| Pitfall | Where | State |
|---|---|---|
| A write through a script file or a variable path is not seen | guard.py writes_definition | deferred: text matching cannot see it; the tracked file shows in the PR diff and the record is bound to it |
| Single-agent sessions can edit stack.json | guard.py, isolate.py | by design: a human is watching |

## Test hygiene

`tests/test_0hermetic.py` sorts first, so discovery points `HOME` at a scratch folder before any module copies the environment: a child that lost `SDLC_DATA_DIR` cannot reach the real telemetry log. The flaky watcher test patched the global `time.sleep`; subprocess waits under load used up its ticks. It now replaces only `fleet_watch`'s clock and never lists real sessions.

| Pitfall | Where | State |
|---|---|---|
| A module run alone, without importing it, is not sandboxed | tests | deferred: the check runs discovery; the three leaking modules import it |

## init probes the base (scripts/init.py)

```mermaid
flowchart TD
  A{repo tracks sdlc.check.json?} -->|yes| K[pack written unprobed; the definition rules]
  A -->|no| R[run each check command] -->|passes| W[write it]
  R -->|cannot start, runner form neither| U[command null, listed unavailable: check is red; next init retries]
  R -->|red, tree clean, count read| T[write with ratchet = count]
  R -->|red otherwise| W
```

The Python pack drops `pytest -x`: stopping at the first failure would make the count meaningless.

| Pitfall | Where | State |
|---|---|---|
| Findings from the session's own edits recorded as baseline | init.py probe | fixed: no ratchet on a dirty tree |
| Probing runs the whole test suite at first init | init.py probe | accepted: it is the baseline the skill already asked for |

## This repo's definition (sdlc.check.json)

Steps: `test`, `test39` (`/usr/bin/python3` when present), `typecheck` (`claude plugin validate .`), `types` (ty 1.5.0, ratchet 107), `lint` (ruff 0.17.8, ratchet 326). Tool versions are pinned so a new release cannot move a count.

| Pitfall | Where | State |
|---|---|---|
| Other merges can raise a count before this lands | sdlc.check.json | re-measure at the last rebase |
| `uvx` needs the network the first time | sdlc.check.json | accepted |

## Review fixes

| Pitfall | Where | State |
|---|---|---|
| A suite that failed to load counted as one finding and passed the ratchet | check.py NOT_RUN | fixed |
| A summary line printed by the code under test outranked the tool's | check.py findings | fixed: the latest summary wins |
| `sh -c`, `eval`, `git checkout/restore`, `dd of=` rewrote the definition | guard.py writes_definition | fixed |
| A branch's own committed failures became the ratchet | init.py on_base | fixed |
| A bad `count` regex crashed check | state.py definition | fixed: the gate stops with a message |
| A ratcheted test step stays green if tests are deleted | check.py | deferred: only findings are counted; the diff shows it |
| Read-only interpreter snippets that also write elsewhere are denied | guard.py | deferred: fails closed |
| Quoted source in tool output read as a load failure | check.py NOT_RUN | fixed: matched at the start of the runner's own lines |
| A fleet agent could auto-merge its own change to the definition | guard.py merges_definition | fixed |
| `gh pr merge <number>` from another clone is judged by that clone's branch, not the PR | guard.py | deferred: needs a GitHub lookup |
| `git am`, `cherry-pick`, `merge` make commits without a green record | guard.py COMMIT | deferred: older than this change |
