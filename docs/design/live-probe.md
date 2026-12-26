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

## Connectors, sandbox and background

```mermaid
flowchart LR
    K[connectors: with and without --strict-mcp-config] --> I[init event: counts per source only]
    B[sandbox: four commands in a linked worktree, sandbox off then on, no way out] --> D[(refs and files on disk)]
    E[sandbox: a third session in auto mode, a write outside asked to run again unsandboxed] --> D
    G[background: bg, stop, resume with no flags, and a manual mode prompt] --> D
    G --> A[claude agents --json: state, status, waitingFor]
```

`background` runs only as `--run --only background --folder <trusted folder>`:

```mermaid
sequenceDiagram
    participant P as live_probe.py
    participant F as new folder inside the trusted folder
    participant C as claude
    P->>C: --bg --settings hook --name unique (stdin closed)
    alt folder not trusted
        C-->>P: Workspace not trusted, nothing starts
    else
        C->>F: touch first.txt, hook logs
        P->>C: stop, then --resume id --bg with no settings
        C->>F: touch second.txt, does the hook log?
        P->>C: --bg in manual mode, touch blocked.txt
        P->>C: agents --json --all: state, status, waitingFor
    end
    P->>C: stop and rm each session it named, by its id, also after Ctrl-C
    Note over P: an id that will not go is named on the screen
```

- Trust given to a folder covers the folders below it, except a git repository nested inside, so the probe's folder
  there is no repository and the question about a linked worktree's own settings is answered "not possible to try".
- `--bg` takes no budget and no turn limit and reports no cost. The time limit bounds it, and each start counts as one
  session's cap (0.60 USD for the three). Claude Code keeps the removed sessions' conversations.
- `sandbox` judges "yes" when the commit and the local push work and the write outside is blocked. Those sessions run
  in manual mode with no unsandboxed retry, so a "blocked" is the sandbox's and not the classifier's.
- `allow` puts the push command in a file of the throwaway repository: a command the user states can clear a block.
- A "Bash" matcher gets a Monitor command as a Bash call, so `monitor` counts Bash calls on both hooks to tell.
- `--folder` must be outside every git repository, so that no session works inside one of the owner's.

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

`live_probe.py [--run] [--only <part>] [--folder <trusted folder>]` (`--folder` only with `--only background`). Without `--run` it prints the parts, the limits and where it works, and starts
nothing. Exit 0 after a run, whatever the answers; 2 when refused or misused.

## Choices

- The result holds only words the probe wrote itself, numbers, and the version number. Nothing a session printed and no
  error text goes into it, so the file can go into this public record as it is.
- A "no" needs the log to show the attempt. A model that did not try gives "unclear".
- Sessions use `--setting-sources project` in an empty folder, so the owner's settings, hooks and installed plugins stay out.
- Every session but those of `connectors` also gets `--strict-mcp-config` and no account connectors.

- A session that fails shows the last line of its error on the screen only, at most 200 characters. When the first
  session fails (no result, or an error that is not its turn or budget limit), the run ends there with exit code 1: a
  login, a flag or the network would fail every part the same way. The same holds when `claude` cannot be started, and for a first
  `--bg` start that fails.

Repairs: none

## Pitfalls

A `--bg` start that raises counts like one that exits with an error; one that timed out may have left a session, so its
name is kept for the clean-up.

| hazard | where | status |
|---|---|---|
| a session, or a command it started, outliving the run | `scripts/live_probe_run.py` `end` | fixed: its group and its descendants are killed |
| a second Ctrl-C cutting a clean-up short | `scripts/live_probe_run.py` `unstoppable` | fixed: signals ignored meanwhile |
| a start with no usable id dropped without a word | `scripts/live_probe_background.py` `Own.remove` | fixed: its name is printed |
| a listing that fails taken for no session | `scripts/live_probe_background.py` `Own.remove` | fixed: ids kept from the start, unconfirmed ones named |
| a command a session detaches and leaves behind after it ends | `scripts/live_probe_run.py` `output_of` | deferred: only its own process group can still be found then |
| a model's words or a path in the published result | `scripts/live_probe.py` `attempt` | fixed: only the kind of an error is kept |
| removing more than this run made | `scripts/live_probe.py` `removed` | fixed: only the path `mkdtemp` returned |
| a connector's name reaching the screen or the file | `scripts/live_probe_session.py` `counted` | fixed: counts only |
| removing a background session this run did not start | `scripts/live_probe_background.py` `Own.remove` | fixed: only ids listed under the names it made |
| the flags and events behave unlike the documentation | every part | deferred: only the owner's run can show it |
