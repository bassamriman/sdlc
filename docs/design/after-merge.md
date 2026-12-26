# after-merge: how many merged pull requests needed a fix afterwards

Status: agreed; being built.

Repairs: none

## What is counted
The `Repairs:` line of a design record is the number. Rule A (any earlier code line removed or changed) only lists
candidates and never vetoes a declared pair. History is estimated by rule B (5 lines or more), shown under its own name.

## Flow: a merge is read once
```mermaid
sequenceDiagram
  participant S as merges.sweep
  participant G as gh
  participant F as followups
  participant R as the store (git)
  participant L as usage log
  S->>G: pr list (the one call already made)
  S->>R: fetch base, only when a merge commit is missing
  loop each merge not yet read, at most READ_SECONDS per sweep
    S->>F: reading(merge, known merges)
    F->>R: records changed by the merge, as in its commit
    alt git does not answer
      F-->>S: unknown
    else
      F-->>S: repairs (None: no line), unreadable names
    end
    S->>L: one followup row
  end
```

A merge row is written before its followup row and rows are never rewritten, so what a later merge repaired is kept on the
later merge's row; the repaired side is derived from it.

| Pitfall | Where | State |
|---|---|---|
| a failed fetch would mark a merge unknown for good | `merges.read_followups` | fixed: left unread |
| a number that is no earlier merge of this repository | `followups.named` | fixed: shown unreadable, tested |
| a record edited by a later commit changes an old claim | `followups.declared` | fixed: read from the merge commit, tested |
| `tests/test_followups.py` already tests something else | tests | the tests are in `tests/test_after_merge.py` |

## Judged by hand, this repository's pull requests 1 to 46
"Repaired" means the pull request corrects wrong behaviour that an earlier one (merged at most 14 days before) introduced.
One judge, from the PR texts, design records and blame; no test was run on old code. `?` could be argued either way and is
left out of the rates. 24 pull requests are repairs, 6 are doubtful, and 25 merges were later repaired.

The last column is rule B below: the merges at least 5 of whose script lines this pull request removed or changed.

| PR | repaired (by hand) | rule B |
|---|---|---|
| 1 | - | - |
| 2 | - | - |
| 3 | - | - |
| 4 | 3 | 3 |
| 5 | - | - |
| 6 | - | - |
| 7 | 6 | 6 |
| 8 | ? | - |
| 9 | - | - |
| 10 | - | - |
| 11 | ? | - |
| 12 | - | - |
| 13 | - | - |
| 14 | 2 | - |
| 15 | - | - |
| 16 | 6 | - |
| 17 | 13 | 10, 15 |
| 18 | 5 | - |
| 19 | 12 | 15 |
| 20 | 12 | 12, 15 |
| 21 | - | 15 |
| 22 | 4, 11 | 15 |
| 23 | - | 17 |
| 24 | 19 | 19 |
| 25 | - | - |
| 26 | 19, 24, 14 | 19, 24 |
| 27 | 22, 11 | 15, 22 |
| 28 | 27 | 15 |
| 29 | 21 | 20, 21 |
| 30 | 10, 17 | 17 |
| 31 | ? | 23 |
| 32 | - | - |
| 33 | 9, 21 | 21 |
| 34 | 31, 27 | 27 |
| 35 | 20 | - |
| 36 | ? | - |
| 37 | - | - |
| 38 | ? | - |
| 39 | 14, 23 | - |
| 40 | - | - |
| 41 | 28, 37, 30 | 27, 28, 30 |
| 42 | 20 | 20, 21, 29 |
| 43 | 23, 31 | 23, 31 |
| 44 | 35, 39, 19 | 19, 20, 26, 39 |
| 45 | ? | - |
| 46 | 27 | 22, 27 |

## Candidate rules, measured on the same history
Per merge, which is what the number counts ("was this merge followed by a fix?"):

| rule | flagged | wrongly found | missed, of 25 |
|---|---|---|---|
| A: any script line removed or changed | 33 | 10 (30%) | 2 (8%) |
| B: A with 5 lines or more | 19 | 3 (16%) | 9 (36%) |
| C: A and a repair word in title or branch | 15 | 2 (13%) | 12 (48%) |
| D: C, commit subjects too (review commits excluded) | 22 | 4 (18%) | 7 (28%) |

Which earlier merge was repaired (pairs, 37 by hand): wrong share A 73%, B 46%, C 52%, D 67%. 9 of the 37 pairs share no
script line at all (a missing limit added elsewhere, a test-only repair, code first moved by a split).

The thresholds and words were chosen while looking at this history, so the rates are optimistic.

Signals that did not hold up: a `Feedback:` line (in no design record here); a test that fails on the old code (not
measured: running tests per merge is far over one second).

## Flow: the changed lines of a merge (rule A, and B from its counts)
```mermaid
flowchart TD
  M[merge commit] --> S{shallow clone?}
  S -- yes --> U[unknown]
  S -- no --> P{one parent and fewer changes than GitHub counted?}
  P -- yes, a rebase merge --> U
  P -- no --> D[diff against the first parent, code files only]
  D --> F[drop tests and prose, lines moved within the merge, hunks only reformatted, blanks and imports]
  F --> B[blame at the first parent, bounded to the 14 days]
  B --> O[count lines per earlier merge of those 14 days]
  D -. over BUDGET_SECONDS, or git does not answer .-> U
```
The row keeps every candidate with its line count; rule B is applied where the figure is computed.

The built rule, run on the history above, gives the measured rule B again (19 flagged, 3 wrong, 9 missed), no unknown
merge, and at most 0.6 s per merge on a loaded machine.

| Pitfall | Where | State |
|---|---|---|
| a rebase merge leaves only its last commit's changes | `followups.whole` | fixed: unknown, tested |
| a long file makes blame walk its whole history | `followups.candidates` | fixed: `--since` and a time budget, tested |
| a reformat that adds parentheses looks like a change | `followups.squashed` | fixed: brackets and commas ignored; a moved bracket that changes meaning is missed |
| lines moved and edited, or moved by an earlier merge (a split), are blamed on the mover | blame | deferred: rates above include it |

## The figure: `mission.followed_by_a_fix`
For a window of N days it judges the merges aged 14 to 14+N days, and compares with those aged 14+N to 14+2N; `from` and
`to` name the dates. Every judged merge had its full 14 days. A share over "14 days old or already repaired" was rejected:
in a window shorter than 14 days it can only be 1 or nothing. Younger merges stand apart as `too_young`, with how many
are repaired already. A repair after day 14 counts in neither period.

```mermaid
flowchart TD
  P[judged merges] --> H{repaired by a later merge within 14 days?}
  H -- yes --> C[count]
  H -- no --> G[counted as not repaired]
  G -. it or a possible repairer unread .-> F[the count is "at least"]
```
No merge leaves the denominator: an unread merge can only add repairs, so `count` is then a floor (`at_least`), with the
number of unread possible repairers beside it (`unread`). Over one in five unread, there is no share ("too many unread to
judge"). Dropping the unrepaired merges instead left only the repaired ones, and a busy repository read as all repaired.
`share` is count over judged merges. Two answers stand side by side and are never added: `declared` (the
`Repairs:` lines, with its cover, unreadable names and "none declared, lines say otherwise") and `estimate by rule B`.
`cover`, `unreadable` and "none declared, lines say otherwise" are counted over the merges that could have repaired a
judged one (same repository, in its 14 days): the lines sit on the repairing merge. `previous` for `declared` is shown
only when both periods have the line in 4 of 5 of those.

History: merges the ledger already knew, or merged before the first sweep, are read once and marked (`read_as_history`),
newest first, `READ_SECONDS` per sweep over all repositories, the rest when the base next moves. No GitHub call is added.
Rows built from git alone (gh not answering) get their followup when gh answers: without GitHub's opening time and counts
a reading could pass as complete.

The declared line has `BUDGET_SECONDS` per merge and the changed lines their own `LINES_SECONDS`; a reading out of time
stays unread for one more sweep, then is recorded unknown. `READ_SECONDS` caps a sweep, and the ledger is stored after each
row.

| Pitfall | Where | State |
|---|---|---|
| a young merge counted as good, or a short window that can only say 1 | `mission.followed_by_a_fix` | fixed: only merges with their 14 days, tested |
| GitHub's listing time used up the reading time, so a large repository was never read | `merges.read_followups` | fixed: only reading spends it, tested |
| cover counted on the judged merges, not on those that could declare | `mission.saying` | fixed, tested |
| an unread repairer removed every unrepaired merge from the share | `mission.figure` | fixed: a floor over all of them, tested |
| 0 shown as the declared share before anybody declared | `mission.declared_figure` | fixed: no share without a single line |
| a huge number in a `Repairs:` line stops every later sweep | `followups.NAMED` | fixed: unreadable, tested |
| an added line elsewhere made a reformat look rewritten | `followups.hunks` | fixed, tested |
| one `blame -L` per line passes the system's argument limit | `followups.ranges` | fixed: one per run of lines |
| a second epic's failed reading erases the first's | `mission.read_twice` | fixed, tested |
| telemetry rows are never rewritten, so a repair cannot be noted on the repaired row | rows | the figure derives it from the later row |
| a loaded machine made a reading time out and stay unknown | `merges.read_followups` | fixed: one more try, tested |
| two repositories of one epic are summed into one figure | `mission.followed_by_a_fix` | deferred: the other merge measures are summed too |
