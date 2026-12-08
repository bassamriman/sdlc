# web-quality: the delivered-experience layer

```mermaid
flowchart LR
  diff --> fe{frontend.py: front-end files?}
  fe -- no --> code[code + system lenses]
  fe -- yes or unknown base --> exp[+ webperf, cls, seo, a11y]
  exp --> ref[arch/references/webperf.md, seo.md, a11y.md]
```

| Pitfall | Where | Status |
|---|---|---|
| a base that cannot be compared would read as "no front-end change" and skip the layer | scripts/frontend.py changed() | fixed, verified |
| a server-side `routes/*.ts` counts as front-end | scripts/frontend.py FRONT_END | deferred: a false positive costs one extra lens, a false negative ships unchecked |
