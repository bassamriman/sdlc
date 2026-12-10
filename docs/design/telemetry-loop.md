# telemetry-loop

Goal: the usage log can judge the plugin by its own results (plan phase 5).

```mermaid
sequenceDiagram
  participant CC as Claude Code
  participant R as record.py
  participant L as usage.jsonl
  CC->>R: PostToolUse (call succeeded)
  R->>L: cmd/skill ok=true
  CC->>R: PostToolUseFailure (call failed)
  R->>L: cmd/skill ok=false
```

Root cause of "0 of 24,705 commands failed": Claude Code fires PostToolUse only for calls that succeed and its Bash response carries no
exit code, so `outcome()` could only ever say true. Failures arrive as PostToolUseFailure, which no hook listened to.

| Pitfall | Where | Status |
|---|---|---|
| PostToolUseFailure payload shape assumed (tool_name, tool_input, error) | scripts/record.py outcome() | inferred; only the event name is relied on |
