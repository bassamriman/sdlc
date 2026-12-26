# Nothing in a fleet sleeps or dies unnoticed

## True alarms

A session listed busy that has written nothing for `stuck_seconds` is not silent when it waits on its own work. It counts
as working, and raises no alarm and reads as `busy` rather than `stuck`, when one of these holds:

- a fleet check slot names the agent and its process is alive;
- `lsof` shows the clone's `.sdlc/check/running.lock` open (`lsof` only looks, so a check that is starting never waits);
- the session's descendants together use at least 5% of a processor (this covers the orchestrator, which has no clone).

`lsof` and `ps` have a 10 second limit. No answer is no evidence, so the alarm is raised and says what was not found.

An alarm is one line: when the session last wrote, what was not found, how to look. A restart comes last.

Limit: a command that only sleeps or waits on the network, holds no check lock and uses no processor still raises the alarm.

```mermaid
flowchart TD
  t[watcher tick] --> q{listed busy, no write for stuck_seconds?}
  q -- no --> n[no alarm]
  q -- yes --> w{slot or running.lock held, or children use CPU?}
  w -- yes --> n
  w -- "no, or lsof/ps gave no answer" --> a[one line: last write, nothing found, how to look]
```

| Pitfall | Where | State |
|---|---|---|
| a probe lock would make a starting check wait | `fleet_delivery.clone_check_runs` | fixed: lsof only looks (verified) |
| `lsof` or `ps` hangs the watcher | `fleet_delivery.probe` | fixed: 10s limit (verified) |
| every process descends from pid 1 | `fleet_delivery.children_cpu` | fixed (verified) |
| a command that only waits on the network still alarms | `fleet_delivery.working` | deferred: nothing shows it |

## A message reaches a sleeping agent

Proof of delivery is that the message was read (the recipient's cursor). A ring the sender was asked to make is recorded
as `asked`: whether it was never sent, failed, or the session was gone, the message is still unread.

| Session | Oldest unread message | What happens |
|---|---|---|
| busy or stuck | any age | never stopped; its hooks hand it the message |
| waiting on a human | any age | never stopped |
| idle with a background task in its job record, a running check, a busy child or a `claude attach` process | any age | never stopped |
| idle | under the limit | nothing; a ring asked for has 120s |
| idle, job record unchanged for the limit too | over the limit | stopped and resumed, once per message, with the cooldown, only when the wake gate is auto |
| idle, job record changed within the limit | over the limit | nothing: it has just had a turn |
| idle, no job record | any | never stopped |
| no process | any | resumed at once |

The limit is 120s for an agent and 900s for the orchestrator's session, where the owner types; `unread_restart_seconds`
in fleet.json wins for both. The watcher ticks every 60s, so an agent is reached after two to three minutes. Several
agents due in one tick are resumed one after another, under the step lock.

What proves "still idle": the listing says idle and the newest file in the session's job folder is older than the limit.
A turn writes the job record when it begins and ends. Both are read again immediately before the stop; a turn that begins
in the seconds between that read and the stop is the remaining risk.

```mermaid
sequenceDiagram
  participant S as sender
  participant W as watcher
  participant A as agent session
  S->>A: ring (asked, may never be sent)
  Note over A: message unread
  W->>W: tick: age and job record older than the limit, no work of its own, nobody attached
  W->>A: read the state again, then claude stop
  alt it began a turn meanwhile
    Note over W,A: nothing is stopped
  else
    W->>A: claude --resume (once for this message)
  end
```

Limit: someone attached from inside the agent view leaves no process or field that tells; only `claude attach` is seen.

| Pitfall | Where | State |
|---|---|---|
| stopping a session that waits on its own background work | `fleet_delivery.in_flight`, `working` | fixed (verified by test) |
| a turn begins between the decision and the stop | `fleet_sessions.attempt_wake` | narrowed to seconds |
| the job record's `inFlight` field is not documented; if it goes, only the check and child signals remain | `fleet_delivery.in_flight` | deferred (inferred) |
| attach from the agent view cannot be seen | `fleet_delivery.attached` | deferred, accepted |
