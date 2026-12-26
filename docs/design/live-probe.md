# Design: the live probe

`scripts/live_probe.py` answers what the plugin only believes about Claude Code. The owner runs it once, from their own
terminal. Nothing in the plugin calls it. The tests use a stand-in for `claude`; it has not been run for real here.

## Flow

```mermaid
sequenceDiagram
    participant O as owner
    participant P as live_probe.py
    participant F as throwaway folder under the home folder
    participant C as claude -p
    O->>P: --run [--only part]
    P->>P: refuse inside a Claude session or a fleet
    P->>F: mkdtemp, one new folder
    loop each part
        P->>P: time left and spent + one session cap under the total, else unclear
        P->>F: local repositories, the hook, a throwaway plugin
        P->>C: one bounded session, own process group
        C->>F: the hook logs each call
        C-->>P: events, total_cost_usd
        Note over P,C: past its time or Ctrl-C: the process group is killed, the session counts as its cap
        P->>F: verdict from the disk, the log and the init event
    end
    P->>F: remove exactly this folder, name it if that fails
    P-->>O: table, then the path of the result file
```

## What each hook part reads

```mermaid
flowchart LR
    R[review: SubagentStop and SubagentHandback hooks of a throwaway plugin] --> L[(hook log)]
    F[failure: hook that crashes or sleeps, with and without onFailure] --> D[(marker file)]
    M[monitor: hooks matching every tool and Bash] --> L
    C[compact: PreCompact prints a word] --> S[PostCompact hook gets compact_summary] --> L
```

- The hook that is too slow has a limit of 2 s and sleeps 20 s, so that slow is not taken for blocked.
- `review` judges the run outside auto mode; the auto mode run only adds where a handed-over report was.

## State of one part

```mermaid
stateDiagram-v2
    [*] --> NotStarted
    NotStarted --> Unclear: limit reached, or an earlier Ctrl-C
    NotStarted --> Running
    Running --> Yes: the disk shows it
    Running --> No: the log shows the attempt and the disk shows no effect
    Running --> Unclear: no result, no attempt, failed control, failed probe, Ctrl-C
```

## Entities

```mermaid
classDiagram
    Part --> Verdict : run returns
    Result --> Verdict
    Ledger : deadline
    Ledger : spent
    Verdict : answer yes, no or unclear
    Verdict : sentence, the probe's own words
```

## API

`live_probe.py [--run] [--only <part>]`. Without `--run` it prints the parts, the limits and where it works, and starts
nothing. Exit 0 after a run, whatever the answers; 2 when refused or misused.

## Choices

- The result holds only words the probe wrote itself, numbers, and the version number. Nothing a session printed and no
  error text goes into it, so the file can go into this public record as it is.
- A "no" needs the log to show the attempt. A model that did not try gives "unclear".
- Sessions use `--setting-sources project` in an empty folder, so the owner's settings, hooks and installed plugins stay out.

## Pitfalls

| hazard | where | status |
|---|---|---|
| a session outliving the run | `scripts/live_probe_run.py` `output_of` | fixed: its process group is killed |
| a model's words or a path in the published result | `scripts/live_probe.py` `attempt` | fixed: only the kind of an error is kept |
| removing more than this run made | `scripts/live_probe.py` `removed` | fixed: only the path `mkdtemp` returned |
| the flags and events behave unlike the documentation | every part | deferred: only the owner's run can show it |
