# improve-reflect

```mermaid
sequenceDiagram
  Hook->>record.py: Bash event
  record.py->>record.py: signature(): script basename + subcommand, redirects dropped
  record.py->>usage.jsonl: kind=cmd sig
  scan.py->>usage.jsonl: kind=scan, slice rule recorded as "slice"
  reflect.py->>usage.jsonl: read(), corrupt lines skipped
  reflect.py-->>skill: skills (uncut), unused = skill dirs - seen
```

| Pitfall | Where | Status |
|---|---|---|
| a corrupt log line crashed reflect | scripts/reflect.py read() | fixed, verified |
| heredoc body leaked into signature | scripts/record.py signature() | fixed, verified |
| slice rule text carried counts | scripts/scan.py rule_name() | fixed, verified |
| rows lacking kind or ts would KeyError in summary | scripts/reflect.py read() | fixed, verified |
| prefix-matched interpreters (nodemon, shellcheck) logged file names | scripts/record.py signature() | fixed, verified |
| spaced redirect target logged as subcommand | scripts/record.py drop_redirects() | fixed, verified |
| separators inside quotes split before shlex | scripts/record.py signature() | deferred, predates branch |
| flag values, emails, tokens and -c/-e payloads logged as subcommand | scripts/record.py subcommand() | fixed, verified |
| heredoc inside quotes dropped the whole command | scripts/record.py tokens_of() | fixed, verified |
| skill rows with null skill or bad ts crashed summary | scripts/reflect.py well_formed() | fixed, verified |
| other plugins' skills hid unused sdlc skills | scripts/reflect.py own_skill() | fixed, verified |
| old sig and scan rule rows split counts until they roll out of the window | scripts/reflect.py | deferred, one window |
| read() loads the whole log before tailing | scripts/reflect.py read() | deferred, predates branch |
