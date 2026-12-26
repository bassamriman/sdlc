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
