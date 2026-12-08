# The perf step

`commands.perf` in `.sdlc/stack.json` is optional. `check` runs it, after the other commands pass, when front-end
files (`scripts/frontend.py`) differ from the recorded base, or when the base is unknown.

- A non-zero exit is red. A tool that is not installed is red too.
- `"perf_timeout_s"` (default 300) bounds the command: over it, the command and its children are killed and the step is
  red. A value that is not a positive number is red too. Give the shell that runs `check` at least that long.
- With `"budgets"`, the command also prints one JSON object per line and route, on stdout:
  `{"route": "/", "lcp_ms": 1800, "cls": 0.02, "js_kb": 142}`
  Every budget is a ceiling (never a score where higher is better): the worst value per metric is held to it. A budget with no reported value is red.
- Without `"budgets"`, the exit code is the whole verdict: use this for tools that assert their own budgets.

Pick what the repo already has; install nothing without a yes.

| Tool | `perf` | Budgets live in |
|---|---|---|
| Lighthouse CI | `pnpm exec lhci autorun` | `lighthouserc` assertions (leave `budgets` out) |
| unlighthouse | `pnpm exec unlighthouse-ci --budget 75` | its config (leave `budgets` out) |
| bundle size report | `pnpm build && node scripts/route-size.mjs` | `budgets.js_kb`, printed by the script |

Starting values: `lcp_ms` 2500, `cls` 0.1, `tbt_ms` 200, `inp_ms` 200, `js_kb` per route from today's size plus a small margin.

Responsiveness: a lab run (Lighthouse) cannot measure INP, so it is judged by total blocking time, `tbt_ms`; `inp_ms` is
for field data only. Budgeting either one holds whichever the run reports (the unnamed one at 200); reporting neither is red.
Never print a lab number as `inp_ms`.
