---
name: clarify
description: Turn a vague requirement or an agent's brief into assumptions, edge cases and questions for the requester (the human, or the orchestrator over the bus). Use before planning when requirements are ambiguous or the task modifies stored data.
argument-hint: "<requirement text>"
allowed-tools: Read, Grep
model: sonnet
effort: low
---
Do not write code. Do not answer your own questions.

Write every assumption to `.sdlc/assumptions.md`, one line each; commits and the PR carry them (`${CLAUDE_PLUGIN_ROOT}/skills/check/references/record.md`).

Output, hard cap 8 bullets:
- Restate the requirement in one sentence.
- 3 assumptions you will proceed on unless corrected.
- 3 edge cases (empty input, boundary, duplicate or replay, permission, concurrent write).
- Questions that change the design, most important first, max 3.
- What you will NOT do.

For data modification always cover: validation rule, status codes or error values, idempotency, atomicity (all or nothing), and delete semantics (hard, soft, reversal).
If a diagram exists under `.sdlc/design/`, turn each pitfall that depends on scale or intent into a question ("this loads every row per request; what data size should I design for?").
Next: `/sdlc:plan <feature>`; for a change under about 20 lines, `/sdlc:red <slice>` directly.
In a fleet session: never wait for answers. Send the open questions to the orchestrator in one bus message, proceed on the stated assumptions (written to `.sdlc/assumptions.md`), and continue to `/sdlc:plan`; revisit only if the answer contradicts an assumption.
