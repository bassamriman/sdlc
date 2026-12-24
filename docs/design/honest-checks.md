# Honest checks

A check always ends, and green says what ran. Only `scripts/check.py`, `perf.py` and `state.py` change.

## A step has a limit

```mermaid
sequenceDiagram
  participant C as check.py
  participant P as perf.bounded
  participant S as step (own process group)
  C->>P: command, limit from timeout_s (1800s unset)
  P->>S: start
  alt ends in time
    S-->>P: exit code, output
  else over the limit
    P->>S: kill the group
    P-->>C: partial output, "timed out after Ns (timeout_s)"
    Note over C: fail, never missing or ratchet
  end
  P->>S: kill the group (leftover children)
```

`timeout_s` is one number or `{step: seconds}`; anything else is a malformed definition (exit 2). It is not part of
the fingerprint: it does not say what green means.

## Pitfalls

| Hazard | Where | State |
|---|---|---|
| A step's child that calls `setsid` itself (a nested check's step is one) leaves the group and survives the limit | `perf.bounded` | deferred, verified |
| `bounded` installs a signal handler, so it works only in the main thread; every caller is there | `perf.bounded` | accepted, inferred |
