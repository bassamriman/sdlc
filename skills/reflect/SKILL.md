---
name: reflect
description: Mine the local usage and feedback logs and propose concrete changes to this plugin - a new verb for a repeated manual command, a changed default, a dead verb to delete, a scan rule to tune. Proposes only; a human approves; never edits the plugin. Use monthly or when the tooling feels off.
argument-hint: "[focus, e.g. a verb or rule]"
allowed-tools: Bash(python3:*), Read
---
Run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/reflect.py"` (last 7 days; `--days N` widens it, `--fleet <epic or folder>` keeps one's rows; `fleets` in the JSON splits by epic/agent) and reason from its JSON only; do not read the raw logs. If it says insufficient data, say so and stop. Also suggest the user runs `/skill-doctor` for the built-in context-cost view; do not duplicate it.

Pattern to mechanic:
- feedback entry: only open ones are listed (pass `--all` to the script to see resolved ones with their `resolved_by`); top of the list, verbatim, with the change it implies.
- a command signature repeated with no skill around it: propose a new verb (name, 3-line spec).
- an intent with no skill following: a discoverability gap; propose a description change on the nearest verb.
- a skill repeated within two minutes: it fails or under-delivers; propose the fix.
- a frequent A > B sequence: propose chaining B into A's `Next:`.
- a scan rule firing far more than the others: suspect noise; propose a precision change, with examples to collect.
- `hook_latency`: hooks run on every tool call. A hook `over_budget` or `regressed` is a proposal near the top, with its count and its median processor time now and before (`cpu_ms`, `previous_cpu_ms`), and its p95 and longest wall time (`p95_ms`, `max_ms`); never propose skipping a check to get faster.
- `mission`: the owner's measures; report them first, one line. Order: `messages_per_merged_pr` for all messages, then without the partner chat, then `silent_hours`; then name the worst of `reverted_merges`, `blocked_spells`, `longest_no_command_minutes`. They measure the epic, they are not proposals on their own.
- `loop`: gate answers, turns lost to API errors (`deaths`), auto-mode `denials`, `wakes` by result, `checks`. A repeated deny or death reason, or wakes that are not `sent`, is a proposal.
- `unused` lists skills with no use in the window: propose deleting each, or a description change if it should be found.

Output, hard cap 12 lines: ranked proposals, each `evidence (counts) - change (file) - confidence strong|weak`. Scope to `$ARGUMENTS` when given. End by asking which proposal to draft; draft only on a yes, as a diff for review, never applied.
