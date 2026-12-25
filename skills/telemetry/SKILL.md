---
name: telemetry
description: "Turn the local usage log on or off, or show its status: /sdlc:telemetry on | off | status. Off by default, stored in the plugin data dir, nothing transmitted. Use before reflect needs data, or to stop recording."
argument-hint: "<on | off | status>"
disable-model-invocation: true
allowed-tools: Bash(python3:*)
---
Run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/record.py" $ARGUMENTS` and relay the line.

What gets recorded when on, all local, in the plugin data dir: `intent` (your prompt, first 280 chars, harness messages skipped), `skill` (which verb ran, args trimmed, ok/failed), `cmd` (command signature only: binary plus subcommand, no arguments or paths), `scan` (which standards rules fired), `start` (each session start: its source and the length of its text). Feedback via `/sdlc:feedback` is written regardless, because invoking it is consent.
