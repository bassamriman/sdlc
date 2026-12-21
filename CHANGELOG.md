# Changelog

Newest first. A PR that changes the plugin bumps `version` in `.claude-plugin/plugin.json` and adds its entry here.

## 0.4.0

- Folder trust: `fleet.py trust --check` (read only) lists the folders Claude Code looks up, stores included; a refused launch names the store and one fleet-wide command; `orchestrate` reports `untrusted` as `{agent: folder}`. Who may trust is unchanged.
- At most one live session per agent: no launch, reset or resume starts a second one; `launch --run` records itself; a duplicate is reported and an idle copy stopped.
- A live fleet session is no longer restarted to deliver a message: senders ring it with `SendMessage`, its hooks deliver, and a stop needs a message unread for `unread_restart_seconds` while idle, once per `restart_cooldown_seconds`, logged in `orchestrator/restarts.log`.
- A stuck session is reported to the owner, not stopped; `fleet.py wake <agent> --force-restart --run` stops it.
- A moved base wakes only open PRs that lack it; no resume runs unless the old process is confirmed gone.
- Standing agents, step 1: a `standing` array in `fleet.json` polls a jsonl file or a read-only Postgres select, dedupes against a ledger and open PRs, and starts one locked-down triage session that writes a digest and proposals, never code. `fleet.py standing [status|once|run|plist]`; `pause` or a stop file is the kill switch. They never count toward the epic.
- A fleet agent can push only its own branch to its publish remote: any other target, a bare `git push` included, is denied.
- `merge_by` in fleet.json (`orchestrator` or `agent`): an agent's `gh pr merge` is denied unless it says `agent`. Unset means `orchestrator` when the fleet has one.
- A pushed branch takes its base by merge, never by rebase; a lease push is the owner's last resort.
- A fleet session never force-pushes, with or without a lease: it is told to merge the base in and push normally.
- Read-only `gh` commands such as `ext list`, `agent-task` and `preview` are no longer taken for merges; `pr done` and `rebase` look at the publish remote.
- `scripts/e2e_allow.py --run` probes whether a hook allow is honoured ahead of the auto-mode classifier.
- One git store per fleet with a worktree per agent (fallback `clone --reference`); dependencies installed once per lockfile hash and copied copy-on-write; fleet-level build and browser caches.
- `fleet.py du`, a free-space launch gate (20 GB by default) and `limits.disk_gb`, a watcher warning, disk rows in telemetry.
- A done agent's worktree is removed once its PR merged; `fleet.py cleanup`, `sweep` (lists only), `migrate` and `deps`.
- The isolation hook ignores quoted text, comments and data heredocs, matches git only at command position, and counts an interpreter's paths only when its code writes. `sh -c`, `eval`, `ssh` and `$(...)` are still judged.
- Interpreter code that writes `.claude` settings, `.claude.json` or `.git/` is denied, naming `fleet.py sync`.
- `SendMessage` to the session's own subagents is no longer asked about.
- Each clone's local settings allow Read and Edit on the agent's folder and `.sdlc/**`; `state.py context set <field> <value>` updates one saved field.
- `fleet.py trust --run` trusts a fleet once, and later clones are marked trusted; `launch` and `orchestrate` refuse an untrusted clone with the way out. New gate `trust` (`ask` or `off`).
- Fleet gates are read live from `fleet.json`; `fleet.py sync` re-pins every folder and `up`, `orchestrate` and `wake` run it.
- An unattended fleet session is denied at an `ask` gate, with the next step (`status blocked:<gate>`), instead of prompting into a dead session.
- A command that is exactly one gated action under an `auto` gate is explicitly allowed. `gh pr merge --delete-branch` now also meets the `branch_delete` gate.
- The review gate no longer reads `--head <own branch>` or a `cd` within the same repository as another HEAD.
- A turn does not end while the session has unread bus messages.
- `retire` never runs `claude rm` and is refused while the agent has unread messages, is busy or has not saved done; only `prune --done` removes sessions.
- Each wake reason reaches an agent once (per-agent lock and ledger); an idle session is first reached with `SendMessage`; a session waiting on a human is never stopped.
- A blocked or in-progress agent whose PR merged reads as done; the watcher retries owed wakes, alarms on a stalled orchestrator and shows a session without a process as `resting`.
- A tracked `sdlc.check.json` is the check definition (`.sdlc/stack.json` only without one); fleet agents cannot write either.
- A declared step whose tool cannot start is red, lint included; a step red on the base is ratcheted so its findings count cannot grow.
- The green record is bound to the definition: one `/sdlc:check` is needed after upgrading. `init` runs each pack command on the base before writing it.

## 0.3.0

- The README, SPEC goal and constraint 2, and plugin.json lead with the fleet mission (hand an epic to a fleet, walk away, trust what merges, gate every outward or irreversible action); the single-agent loop comes second.
- The launch prompt sends agents to `/sdlc:clarify` on an ambiguous brief and to `/sdlc:debug` on an unclear failure; the descriptions of clarify, debug, par, ide, telemetry, arch and standards say when to use them.
- `scripts/fleet.py` is split into `fleet_core`, `fleet_sessions`, `fleet_clean`, `fleet_launch`, `fleet_waves`, `fleet_watch`, `fleet_view` and `fleet_lifecycle`, each under 300 lines; `fleet.py` keeps the command line and still exports every name. Behaviour and command line are unchanged. Tests patch a fleet function everywhere it is bound with `tests/fleetpatch.py`.

## 0.2.0

- Telemetry records failed commands and skills (PostToolUseFailure), tags prompts sent by the fleet `by: fleet`, and names each row's agent and epic.
- Feedback entries close with `record.py resolve <id> <PR or commit>`; reflect lists only open ones (`--all` for the rest).
- reflect takes `--days N` (default 7) and `--fleet <folder>`, splits by project, and reports mission metrics: human interventions per merged PR, minutes blocked on a human, wakes per agent, PR open to merge time.
- Session start prints one line when the plugin checkout is behind its origin.

## 0.1.0 (PRs 1 to 8)

- PR 1, reflect: corrupt log lines skipped, `unused` skills and uncut counts reported, command signatures never carry data (scripts by basename, heredoc fallback, no flag values), only well-formed rows are read, only this plugin's skills count as unused.
- PR 2, gates: `review=require` denies `gh pr create` unless the review recorded the current HEAD; wrap records the review after its last commit; prlink records every PR create form the PR gate judges; PR aliases, moving HEADs and git reads hiding writes no longer bypass gates; check prints the commit record template; the generic pack lints with `git diff --check`.
- PR 3, fleet: honest launch records, `pr-open` read only from the hook's recorded PR, no relaunch on a failed listing, a follow-up PR is not read as merged, `orchestrate` reports `behind_base`, leaner launch prompt, CLI usage.
- PR 4, wake and save: save and orchestrate write one fact per line, the orchestrator is woken once idle when a message found it busy, a lifted `pr-open` that merged reads as done, status names the agent beside its session.
- PR 5, fleet ops: `fleet.py pause` and `resume`, `fleet.py agents` (sessions keyed by recorded id), bus messages delivered to a busy agent after its next command, `check_slots` limits concurrent checks, watcher wakes on a failed step.
- PR 6, web quality: front-end lenses in review (web performance, layout stability, SEO, accessibility), a perf command with budgets in check, Core Web Vitals deltas from the run smoke test, the user-visible impact line in wrap and the PR body, hook p95 latency against a 50 ms budget in reflect.
- PR 7, perf follow-ups: `perf_timeout_s` bounds the perf command (default 300 s), leftover children are killed, lab responsiveness is judged by `tbt_ms`, a bad stack.json is tolerated.
- PR 8, session names: a session's launch flags are restored when its job record is gone, `fleet.py rename` gives a retitled session its name back, documented why sessions lose names.
