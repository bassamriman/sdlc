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
