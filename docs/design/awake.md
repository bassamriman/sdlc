# Nothing in a fleet sleeps or dies unnoticed

## True alarms

A session listed busy that has written nothing for `stuck_seconds` is not silent when it waits on its own work. It counts
as working, and raises no alarm and reads as `busy` rather than `stuck`, when one of these holds:

- a fleet check slot names the agent and its process is alive;
- `lsof` shows the clone's `.sdlc/check/running.lock` open (`lsof` only looks, so a check that is starting never waits);
- the session's descendants together use at least 5% of a processor (this covers the orchestrator, which has no clone).

`lsof` and `ps` have a 10 second limit. No answer is no evidence for an alarm, so it is raised and says what was not found;
for a stop it is the opposite: nothing is stopped unless every question got an answer and the job record can be read.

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

A ring stops nobody, so it is also asked for when the listing says busy but the job record says no turn is under way
(`tempo` idle or blocked): a background task keeps the listing at busy long after a turn ends. Such a session is still
never stopped, so there the ring is the only delivery before its next turn, and one lost ring must not be the last: a
later send or orchestrate step asks again, at most every five minutes.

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
| stopping a session that waits on its own background work | `fleet_delivery.left_alone` | fixed (verified by test) |
| a turn begins between the decision and the stop | `fleet_sessions.attempt_wake` | narrowed to seconds |
| the job record's `inFlight` field is not documented; if it goes, only the check and child signals remain | `fleet_delivery.in_flight` | deferred (inferred) |
| attach from the agent view cannot be seen | `fleet_delivery.attached` | deferred, accepted |

## A fleet that cannot work says so once

`StopFailure` gives `error`, and optionally `error_details` and `last_assistant_message`; no field carries a reset time.
`rate_limit`, `authentication_failed`, `oauth_org_not_allowed`, `account_on_hold`, `billing_error` and
`cloud_credential_error` are the account's: every session on it fails alike. The hook writes only the kind and times to
`orchestrator/pause.json`, never the text. A death counts only when its session id is that agent's (when none is known yet,
an id of the right shape from a listed name), since a claude started from an agent's shell inherits the environment. A usage limit's text names a time and a zone, as in `resets 3am (Europe/Paris)`: that
form alone is read for a time; a time just passed, or any other wording, means a try every 12 minutes.

```mermaid
stateDiagram-v2
  [*] --> working
  working --> paused: a turn ends on the account
  paused --> paused: a trial fails, wait again
  paused --> working: a trial has lasted 120s, or a failed session is busy again
```

While paused the fleet's own wakes and rings are held back (`paused`). A person's `fleet.py wake` still goes through. The
watcher's one trial needs the wake gate at auto, ends at the first session it touches, and stops a live one only under the
same rules as delivery; when the gate is not auto the notice says to wake one by hand. The owner is told once (log and desktop notification), and the status page shows the pause. A
failure within 30 minutes of a recovery is the same outage. On recovery the failed sessions' wake ledgers are cleared, and
each one, except the trial and those at work again, gets one bus message to look at its tree and last check and go on; a
session that died with its mail read or its PR open has no other reason to be woken.

A schedule of its own (`session_cron`, nothing queued) does not protect a session: it survives a stop and resume. Any
other task in the job record, named or not, does, and its messages wait for that task. Standing agents are outside the epic and their deaths pause nothing.

Trials go to the session tried longest ago, so sessions that cannot resume never keep the others from being tried.

With agents not done, a fleet with no turn, check, commit or message for 15 minutes is told to the owner once, with each
agent's status. Nothing open is silence; new activity starts a new spell.

| Pitfall | Where | State |
|---|---|---|
| several dying sessions write the pause at once | `events.pause_edit` | fixed: lock and atomic swap |
| the trial stops a session that is at work or attached | `events.try_one`, `fleet_delivery.left_alone` | fixed (verified) |
| a trial seen busy lifts the pause before it has lasted | `events.recovered` | fixed (verified) |
| a death written while the watcher lifts the pause is lost | `events.account_tick` | fixed (inferred: compared under the lock) |
| a limit raised early is not tried before the named time | `events.account_death` | deferred: a person's wake goes through |
| the reset wording changes | `events.RESETS` | safe: falls back to every 12 minutes |
| a trial that retries for over 120s before failing lifts the pause early | `fleet_delivery.recovered` | deferred: it pauses again, without a second notice |
| a brief per-minute limit pauses the fleet for up to 12 minutes | `events.ACCOUNT` | deferred: the hook does not tell the two apart |
