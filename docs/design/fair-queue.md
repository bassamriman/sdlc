# fair-queue: the fleet's check slots have an order

Repairs: none

## Problem
A fleet's check slots went to whoever asked first in the second one became free. A `land` for a finished pull request could
wait behind checks started long after it, and it printed nothing while it waited.

## Order (scripts/check_queue.py)
A land before every check; within one kind, by arrival. A running check is never stopped.

A waiter's place is a file in `<root>/.sdlc/slots/`, `wait-<rank>-<arrival ns>-<pid>.lock`, holding agent, pid, since and kind.
The waiter holds an exclusive lock on it for as long as it waits. Only the first live, moving place tries the slot locks.
- Dead: the kernel drops the lock with the process, so the next look removes the file. A reused process number changes nothing,
  which is why no start time is compared here (the slot's holder record still needs it, for a process group).
- Hung: a waiter touches its file at every look. One seen untouched for `STALE_S` by the looker's own monotonic clock is
  passed over; it keeps its file and its place for when it moves.
- A crash at any point leaves at most an unheld file, which the next look removes. No daemon, no counter, no second lock.

The slot's lock stays the truth: the queue only says who tries for it, so two checks never share a slot.

```mermaid
sequenceDiagram
    participant W as waiter (check or land)
    participant Q as slots/wait-*.lock
    participant S as slots/<n>.lock
    W->>Q: create, lock, rename into place
    loop until it has a slot
        W->>Q: touch own place, list those before it
        Q-->>W: unheld file: removed (dead). Untouched STALE_S: passed over (hung)
        alt nobody live before it
            W->>S: try lock (never waits)
        else
            W->>W: say what it waits for, sleep
        end
    end
    W->>Q: remove own place
```

## Older copies beside this one
An older `check.py` sees no places (it opens only `<n>.lock`) and keeps trying once a second. It can take a slot out of turn:
that is today's behaviour, not a new one. It shares no slot, and the first in line looks every 0.1 s, so it is rarely beaten.

## Cost
One directory listing per waiter every 0.5 s (0.1 s for the first in line). A newly arrived waiter sees a hung one as live for
`STALE_S` seconds before it passes it.

## Pitfalls
| Pitfall | Where | State |
|---|---|---|
| a place seen before its owner locked it is removed | `check_queue.Place.__init__` | fixed: locked before it is renamed into place |
| a hung waiter keeps everybody behind it | `check_queue.Place.moving` | fixed, tested |
| an older copy takes a slot out of turn | `check_queue.acquire_slot` | deferred: it cannot be told of the queue; no slot is shared |
| a second land of the same repository waits for the first before it enters the queue | `land_tree.one_at_a_time` | deferred: they share a worktree |
