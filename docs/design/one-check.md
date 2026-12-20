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
