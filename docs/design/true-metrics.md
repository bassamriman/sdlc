# True metrics

Owner messages per merged PR was reported far too high: most merges were never seen, and prompts written by machines were
counted as the owner's. This record says what changed.

## Merge rows

Before: one `gh pr view` per done agent, for its one saved PR. After:

```mermaid
sequenceDiagram
    participant S as sweep (every step)
    participant G as git
    participant H as gh
    participant L as ledger + usage log
    S->>G: ls-remote base (30s)
    alt tip unmoved or no answer
        G-->>S: nothing to do
    else tip moved
        S->>H: pr list --state all (60s)
        alt gh answered
            S->>L: one row per new owner/name#number, note the tip
        else gh failed
            S->>G: fetch base (60s), log --first-parent noted..tip
            S->>L: rows source git, tip not noted
        end
    end
```

| Pitfall | Where | State |
|---|---|---|
| two sweeps log one merge twice | `scripts/merges.py` `sweep` (flock, ledger saved per source) | fixed, inferred |
| a later gh answer repeats a git row | `scripts/merges.py` `note` | fixed, verified by test |
| tip moves although gh did not answer, so merges are lost | `scripts/merges.py` `visit` | fixed, verified by test |
| a crash between a row and the ledger save writes it again | `scripts/merges.py` `sweep` | deferred: window of one source; mission counts distinct URLs |

`merges.sweep` reads each source repository's base tip with `git ls-remote` (30s). An unmoved tip costs no gh call. A moved
one costs one `gh pr list --state all --base <base> --limit 1000 --json number,url,title,state,createdAt,mergedAt,closedAt,
mergeCommit,headRefName,additions,deletions,changedFiles`.

- The listing was run by hand, read-only, on 2026-12-24: every field is present and `mergeCommit` is `{"oid": ...}`. A large
  repository takes longer to list than `gh_out`'s 20s allows, so the listing has its own limit of 60s and no second query.
- The noted tip moves only after gh answered. While it does not answer, the base is fetched (60s) and rows come from the
  first-parent merge commits (`source: git`); a failed fetch writes nothing.
- A repository's first sweep marks what merged before it `backfill: true`. The old ledger (a list of URLs) is read as seen.
- The ledger keeps url, number, merged_at and agent name per PR. Titles and branch names are never stored.
- The source's `github` remote is used when it has one, so a fleet built on a local checkout still sees GitHub's merges.

`merges.recent(root, hours=24)` is the one reader for other modules: url, number, merged_at and agent from the ledger,
newest first, `[]` when the ledger is missing or broken. It never asks GitHub.

## Who wrote a prompt

`record.AUTOMATED` maps a prompt's prefix to `fleet`, `schedule`, `notice` or `peer`; only what matches none is `human`.
No list knows a wording a model invents next, so `mission.owner_rows` also drops a text of 40 characters or more sent word
for word three times or more in one session. Short answers ('yes') stay the owner's. The logged text is cut at 280
characters, so two long prompts that differ only after that point compare as equal.

## The ratio (`scripts/mission.py`)

| Figure | Definition |
|---|---|
| merged PRs | distinct `merge` rows with `merged_at` in the window, backfill included; a `pr done` run is not a merge |
| all messages | every owner prompt and typed verb, orchestrator and rows without an agent (also counted apart) |
| without the partner chat | minus agents typed to more than 40 times in the window; the orchestrator is never one |
| to build agents only | agents other than the orchestrator and partners |
| old definition | the previous computation over the new merge rows, so not exact; kept for one release |
| silent hours | gaps of 1h or more between owner messages: share of merges in them, merges per silent and per attended hour |
| longest stretch without a command | per fleet, while any agent's last status is in-progress |
| blocked spells | ended by the owner (typed to that agent), by the agent's next status, or still open |

The fixture in `tests/test_mission.py` uses invented round numbers with both faults in them: merges by agents that saved
nothing, and a check repeated by a machine. No copy of real rows was supplied, so this is not verified on real data.

## Deaths

A `death` row carries `sid` (as every hook row does) and, when the StopFailure event has one, `agent_id`: without it a
helper agent's usage-limit death reads as the death of the fleet session.

## Key names of the SubagentStop event

After the reviewer finishes, a `review-keys` row holds the event's sorted top-level key names and the agent type, no
value. `events.row` never raises, so an unwritable log leaves the gate record and the exit code as they were. A later
round reads these rows before putting the reviewer's verdict in the record.

## The reflect skill

`skills/reflect/SKILL.md` reports all messages first, then without the partner chat, then silent hours, and no longer pins
a model or effort.

## After review

- Silent hours start at the first logged row, not at the start of the window.
- The ratios still count backfilled merges inside the window. In a new fleet's first window that includes merges from before
  the fleet: read the first one with that in mind.

| Pitfall | Where | State |
|---|---|---|
| one PR, two rows, when the remote spells owner/name in another case | `scripts/merges.py` `key_of` | fixed, verified by test |
| a second step waiting on the sweep's lock | `scripts/merges.py` `sweep` | fixed, verified by test |
| while gh is down every step repeats up to 150s of calls per repository; no total budget | `scripts/merges.py` `sweep` | deferred: each call is limited and a down gh usually fails fast |
| a commit subject ending `(#N)` that names an issue gives a git row | `scripts/merges.py` `git_row` | deferred: only a direct commit on the base while gh is down |
| a row first written from git has no size or open time | `scripts/merges.py` `note` | deferred: the log is append-only and a PR has one row |
