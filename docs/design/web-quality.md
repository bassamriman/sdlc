# web-quality: the delivered-experience layer

```mermaid
flowchart LR
  diff --> fe{frontend.py: front-end files?}
  fe -- no --> code[code + system lenses]
  fe -- yes or unknown base --> exp[+ webperf, cls, seo, a11y]
  exp --> ref[arch/references/webperf.md, seo.md, a11y.md]
```

```mermaid
sequenceDiagram
  check.py->>stack.json: check commands
  check.py->>perf.py: gate(), only after they pass
  perf.py->>frontend.py: front-end files since base?
  alt none
    perf.py-->>check.py: pass, silent
  else some, or base unknown
    perf.py->>commands.perf: run
    commands.perf-->>perf.py: exit code, JSON metric lines
    perf.py-->>check.py: red on exit, over budget, or unreported budget
  end
```

```mermaid
sequenceDiagram
  run--smoke->>perf.py: measure base --dir <base worktree>
  run--smoke->>perf.py: measure head
  perf.py->>.sdlc/perf: rows + stamp (commit; head also tree hash)
  run--smoke->>perf.py: delta
  perf.py-->>run--smoke: route metric base -> head, or "not measured"
```

```mermaid
sequenceDiagram
  host->>hook: guard / isolate / nudge / deliver
  hook->>hooktime.py: timed(name, main)
  hooktime.py-->>host: main's exit code and output, untouched
  hooktime.py->>hooks.jsonl: ms, only with telemetry on; errors swallowed
  reflect.py->>hooks.jsonl: p95 per hook, latest version vs previous, 50 ms budget
```

| Pitfall | Where | Status |
|---|---|---|
| a base that cannot be compared would read as "no front-end change" and skip the layer | scripts/frontend.py changed() | fixed, verified |
| plain components, dependency and bundler changes skipped perf; a failed git listing read as no change (review) | scripts/frontend.py | fixed, verified |
| a server-side `src/*.ts` or `routes/*.ts` counts as front-end | scripts/frontend.py FRONT_END | deferred: a false positive costs one extra lens, a false negative ships unchecked |
| a budget nobody measured would pass silently | scripts/perf.py budget_failures() | fixed, verified |
| NaN or a string value compares as under budget | scripts/perf.py budget_failures() | fixed, verified |
| a perf command can hang the check; no other step has a timeout either | scripts/perf.py gate() | deferred |
| numbers from an earlier tree or a failed run reported as current | scripts/perf.py numbers(), measure() | fixed, verified |
| lab numbers vary run to run, so a small delta may be noise | skills/run/references/smoke-perf.md | deferred: the reference says to say so |
| SEO tag detection reads changed lines, so a tag built from variables is missed | scripts/perf.py seo_changes() | deferred: the seo lens reads the code |
| a logging error would turn a gate's answer into a crash | scripts/hooktime.py timed() | fixed, verified |
| timing rows on every Bash call would push other records out of reflect's window | scripts/hooktime.py: own hooks.jsonl | fixed, verified |
| startup is measured as CPU time, so a cold disk is under-counted | scripts/hooktime.py timed() | deferred: no cheap process start time on macOS |
| hooks.jsonl grows without rotation, like usage.jsonl | scripts/record.py append() | deferred |
