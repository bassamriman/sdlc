# Trust from a phone

Claude Code keys folder trust on the repository: a linked working copy is looked up as its shared store under
`<root>/.sdlc/repos/`, so marking `<root>/<agent>/<repo>` does nothing for it.

```mermaid
flowchart LR
  A[root/agent/repo worktree] -->|trust_key| S[root/.sdlc/repos/name-hash]
  C[reference clone] -->|trust_key| C
  F[resources, orchestrator] -->|trust_key| F
  S --> J[(.claude.json)]
  C --> J
  F --> J
```

## `fleet.py trust --check`
Read only, allowed from any session. One line per key with the folders that hang on it; exit 0 all trusted, 1 some not,
2 the trust file cannot be read (nothing is claimed then). `fleet.py trust` lists the same keys, including stores with
no working copy yet, and `--run` marks them.

## Refused launch
```mermaid
sequenceDiagram
  participant O as orchestrate
  participant T as trust.py
  participant H as owner
  O->>T: refusal(root, agent repo)
  T-->>O: "not launched: <store>" + one fleet command
  O->>H: once per folder, naming the agents on it
  O-->>O: untrusted = {agent: folder}
```

## Who may say yes (research, 2026-12-21, code.claude.com/docs)

Question: does a channel carry an answer that only the human can give, in `auto` or `dontAsk`, remote control included?

| Channel | Human asked? | Other things that can produce the same signal |
|---|---|---|
| PreToolUse hook `ask` | auto: "normally sends the tool call to the permission prompt, and the classifier doesn't decide it". dontAsk: denied (inferred from the general rule) | a PermissionRequest hook, `--permission-prompt-tool`/`canUseTool`, a mod's `tool.check`. No hook input says who approved |
| permission prompt, `ask` rule | auto: yes. dontAsk: denied | the same three |
| AskUserQuestion | background and remote control: waits. dontAsk: denied | a PreToolUse hook (`updatedInput`), the `askUserQuestionTimeout` setting |
| UserPromptSubmit | n/a | no documented field tells typed text from resume, peer, cron or channel text |
| MCP elicitation | yes | an Elicitation hook |

Peer SendMessage, `claude --resume` text, a bus message and a scheduled prompt are documented as prompts, not as answers to
a permission dialog. Not documented: whether an allow rule overrides a hook's `ask`, what `bypassPermissions` does with it,
and remote control's permission screen.

### Decision: who may trust does not change
No channel is human-only in a way the plugin can verify, so item 2 of the brief is not built.
- A prompt can be answered by configuration (hooks, mods, a prompt tool) that the plugin cannot enumerate, and no input
  says a human answered.
- A script run from a session has no input a session cannot also write: if the guard's command pattern misses a spelling,
  no prompt appears and the script cannot tell. Today the script's own refusal in a fleet session covers that miss.

`fleet.py trust --run` stays the owner's own shell only. What the owner gets over remote control is the exact folder, the
read-only check and one command to run once at a keyboard; after that one run, new stores are marked by the plugin.

## What a permission-prompt channel would need (for the owner to decide; not built)

The channel: the guard answers `ask` to the orchestrator's `fleet.py trust --run`, and the human approves the prompt.
It is acceptable only if nothing but the human can answer that prompt, and the command cannot run without it.

| Can a fleet session install an answerer? | What stops it today |
|---|---|
| PermissionRequest or PreToolUse hook in the clone's or orchestrator's `.claude/settings*.json` | isolate.py denies edit-tool writes, and shell and interpreter writes it recognises |
| Hook or mod under `~/.claude` | outside the workspace: edit tools denied; a recognised shell write asks, which is a denial in `auto` |
| Plugin or mod files inside the workspace (not settings) | nothing; whether Claude Code loads one without a settings entry was not checked |
| Hook in settings committed to the repository the agent works on | nothing on merge; a human reviewing the PR |
| `--permission-prompt-tool`, `canUseTool` | set by whoever starts the session; the fleet's launch and wake commands pass neither |

The guards read command text, so they are heuristics, not a sandbox: code that builds a path or a command in pieces can
pass them. A later slice would need (1) a check at run time that no PermissionRequest hook, mod or managed rule can
answer, for which no documented listing exists; (2) proof inside the script that a prompt was shown, which no hook input
gives; and (3) the undocumented cases above (allow rule against hook `ask`, `bypassPermissions`, mods) tested on the
installed version.

## Docs
README and the fleet reference explain the store, `trust --check` and the `sdlc-trust` function.

The orchestrator folder is listed and marked before it exists (the launch that creates it needs it), and a new
reference clone marks its store too, so a trusted fleet reads as trusted from `--check`.
