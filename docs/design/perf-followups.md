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
      bounded->>shell: SIGKILL what is left of the group
      bounded-->>caller: output, judged as before
    end
  end
```

## Flow: which responsiveness budget applies

Before: every budgeted metric had to be reported, so `inp_ms` was always red under a lab tool.

```mermaid
flowchart TD
  b{tbt_ms or inp_ms budgeted?} -- no --> skip[responsiveness not judged]
  b -- yes --> r{what do the rows report?}
  r -- tbt_ms: lab --> t[hold to budgets.tbt_ms, else 200]
  r -- inp_ms: field --> i[hold to budgets.inp_ms, else 200]
  r -- neither --> red[red: responsiveness not reported]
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
| a run reporting no responsiveness number must not pass by dropping both budgets | scripts/perf.py applicable() | fixed, verified |
| an existing inp_ms-only stack.json is now green in a lab run whose TBT is at most 200 | scripts/perf.py applicable() | deferred: the intended change |
| a script that prints a lab number as inp_ms is taken for field data | skills/check/references/perf.md | deferred: the source is not visible in a row; the reference forbids it |
| a server left in the background after a normal exit keeps its port (review) | scripts/perf.py kill_group() | fixed, verified |
