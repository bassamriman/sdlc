# Core Web Vitals in the smoke test

Only when front-end files changed. `perf` below is `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/perf.py"`.

1. Pick the command: `commands.perf` when it prints metrics (`check/references/perf.md`), else a Lighthouse the repo
   already has: `pnpm exec lighthouse <url> --output=json --output-path=stdout --quiet --chrome-flags=--headless`,
   once per changed page, at most 3 pages. Neither available: report "CWV not measured: no perf tool". Install nothing.
2. Head: with this clone's app up, `perf measure head -- '<command>'`.
3. Base: `git worktree add --detach .sdlc/base-tree <base_sha>`, boot it on other ports the same way, then
   `perf measure base --dir .sdlc/base-tree -- '<command against the base URL>'`. Stop it and
   `git worktree remove .sdlc/base-tree`. If the base cannot boot cheaply, skip: the report says "(no base)".
4. `perf delta` prints one line per route and metric. Report those lines verbatim.

Measure a production build when the repo has one; a dev server inflates every number. Lab runs vary: call a change
under 10 percent noise unless it repeats. Lighthouse has no INP; `tbt_ms` is the lab stand-in.
