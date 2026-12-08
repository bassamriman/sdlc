# perf-followups

## Flow: the bounded perf command (gate and measure)

```mermaid
sequenceDiagram
  caller->>bounded: command, perf_timeout_s (default 300)
  alt timeout not a positive number
    bounded-->>caller: no result: red, command never started
  else
    bounded->>shell: own process group, output to temp files
    alt over the timeout, or SIGTERM
      bounded->>shell: SIGKILL the group
      bounded-->>caller: no result: red, "timed out after Ns"
    else
      shell-->>bounded: exit code
      bounded-->>caller: output, judged as before
    end
  end
```

## Pitfalls

| hazard | where | state |
|---|---|---|
| the no-front-end test matched "perf" anywhere in the output, including the clone's own path | tests/test_webq_perf.py | fixed, verified |
| the perf command could hang check, and its fleet check slot, for ever | scripts/perf.py bounded() | fixed, verified |
| killing only the shell leaves its children running | scripts/perf.py bounded() | fixed, verified |
| a child holding the output pipe blocks the read after the shell is gone | scripts/perf.py bounded() | fixed, verified |
| a child that opens its own session, or a SIGKILL of check itself, can leave processes behind | scripts/perf.py bounded() | deferred: nothing waits on them |
| the test, typecheck and lint steps still have no timeout | scripts/check.py run() | deferred: outside this brief |
