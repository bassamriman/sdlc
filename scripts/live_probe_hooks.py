"""The one hook every part of the live probe uses, and the throwaway plugin or settings file that carries it. Python 3.9+.

The hook writes one line per call to a log inside the throwaway folder; verdicts are read from that log and from the
disk, never from what a model says. Its first argument says what it then does."""
from __future__ import annotations

import json
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

PLUGIN = "sdlc-probe"

HOOK = r'''import json, os, sys, time
mode, log = sys.argv[1], sys.argv[2]
word = sys.argv[3] if len(sys.argv) > 3 else ""
event = json.load(sys.stdin)
given = event.get("tool_input") or {}
holds = lambda text: bool(word) and word in str(text)
transcript = str(event.get("agent_transcript_path", ""))
said = [line for line in open(transcript, errors="replace") if '"assistant"' in line] if os.path.isfile(transcript) else []
row = {"mode": mode, "event": event.get("hook_event_name"), "tool": event.get("tool_name"), "fields": sorted(given),
       "command": str(given.get("command", "")), "agent_type": event.get("agent_type"),
       "holding": sorted(key for key, value in given.items() if holds(value)),
       "in_last": holds(event.get("last_assistant_message", "")), "in_message": holds(given.get("message", "")),
       "in_summary": holds(event.get("compact_summary", "")), "in_transcript": any(holds(line) for line in said), "unsandboxed": bool(given.get("dangerouslyDisableSandbox"))}
with open(log, "a") as out:
    out.write(json.dumps(row) + "\n")
if mode == "allow" and row["command"].strip() == word:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                             "permissionDecisionReason": "sdlc probe"}}))
if mode == "say":
    print("Keep the word " + word + " in the summary, spelled exactly so.")
if mode == "sleep":
    time.sleep(20)
if mode == "crash":
    sys.exit(1)
'''


@dataclass(frozen=True)
class Hook:
    mode: str
    word: str = ""


def command_hook(folder: Path, hook: Hook) -> dict:
    """A hook entry running the probe's hook; the log is `log.jsonl` beside it."""
    script = folder / "hook.py"
    script.write_text(HOOK)
    words = [sys.executable, str(script), hook.mode, str(folder / "log.jsonl"), hook.word]
    return {"type": "command", "command": " ".join(shlex.quote(word) for word in words)}


def rows(folder: Path) -> list:
    log = folder / "log.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def write_settings(folder: Path, settings: dict) -> Path:
    path = folder / "settings.json"
    path.write_text(json.dumps(settings))
    return path


def write_plugin(folder: Path, hooks: dict, agents: dict | None = None) -> Path:
    """A throwaway plugin with these hooks and these agents, each agent given as its whole file."""
    plugin = folder / "plugin"
    files = {".claude-plugin/plugin.json": json.dumps({"name": PLUGIN, "version": "0.0.1"}),
             "hooks/hooks.json": json.dumps({"hooks": hooks}),
             **{f"agents/{name}.md": text for name, text in (agents or {}).items()}}
    for name, text in files.items():
        (plugin / name).parent.mkdir(parents=True, exist_ok=True)
        (plugin / name).write_text(text)
    return plugin
