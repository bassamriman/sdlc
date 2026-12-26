#!/usr/bin/env python3
"""SessionStart: name the verbs and report repo state (pack, base, plan, timebox)."""
from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from pathlib import Path

import drift
import gates
import plugin_update
import record
import state as st

SOURCES = ("startup", "resume", "clear", "compact")
printed = 0


def say(line: str) -> None:
    global printed
    printed += len(line) + 1
    print(line)


event = json.load(sys.stdin) if not sys.stdin.isatty() else {}
root = st.root(event.get("cwd"))
state = st.load(event.get("cwd"))
say("sdlc verbs: init orient clarify plan red step why check debug review standards arch diagram wrap | pr rebase save load | "
      "run ide telemetry feedback reflect | fleet orchestrate sessions par")
say("Flow: orient > clarify > plan > (red > step > why > check > commit)* > standards/arch > wrap. Tiny change: skip plan.")
say("Type them namespaced: /sdlc:<verb> (for example /sdlc:rebase, /sdlc:reflect); a bare /rebase does nothing.")
plugin_root = Path(__file__).resolve().parent.parent
try:
    if drifted := drift.line(plugin_root):
        say(drifted)
    drift.refresh(plugin_root)
except Exception:  # a missing git or an unwritable data folder must not cost the rest of the session start
    pass
with contextlib.suppress(Exception):  # an unwritable fleet folder: the session then shows as unknown
    plugin_update.record_loaded(plugin_root, event)
if workspace := os.environ.get("SDLC_AGENT_WORKSPACE"):
    pinned, live = os.environ.get("SDLC_GATES", ""), gates.live()
    shown = ",".join(f"{k}={v}" for k, v in live.items()) if live else pinned or "default"
    say(f"Fleet agent workspace: {workspace} (edits outside it are denied; gates: {shown}).")
    if live and gates.parse(pinned) != live:
        say("sdlc: the gates pinned in this folder differ from fleet.json; the hooks use fleet.json. Run fleet.py sync to re-pin.")
    if os.environ.get("SDLC_FLEET_ROOT"):
        import bus
        fleet_root, me = bus.identity()
        unread = bus.unread_count(fleet_root, me)
        script = f'python3 "{os.path.dirname(os.path.abspath(__file__))}/../scripts/bus.py"'
        if bus.standing(fleet_root, me):  # the hooks show a standing agent nothing, so it keeps the command to read
            say(f"Fleet bus: you are {me}; {unread} unread message(s). Read: {script} inbox; send: bus.py send <agent|all|orchestrator> <text>.")
        else:
            say(f"Fleet bus: you are {me}; {unread} unread message(s), shown to you with your next prompt or command. "
                  f"Send: {script} send <agent|all|orchestrator> <text>.")
orchestrator = os.environ.get("SDLC_FLEET_ROOT") and os.environ.get("SDLC_AGENT_NAME") == "orchestrator"
if not (root / ".sdlc" / "stack.json").exists():
    if not orchestrator:  # its folder is not a repository, so there is nothing to set up
        say("Stack pack: none, run /sdlc:init")
else:
    plan = root / ".sdlc" / "plan.md"
    slices = len(re.findall(r"^\s*-?\s*Slice\s+\d+", plan.read_text(), re.M)) if plan.exists() else 0
    say(f"Stack pack: loaded. Base: {state.get('base_ref') or 'unset'}. Plan: {f'{slices} slices in .sdlc/plan.md' if slices else 'none'}.")
    context = root / ".sdlc" / "context.md"
    if context.exists():
        digest = re.findall(r"^\*\*(Status|Branch|Next)\*\*:?\s*(.+)$", context.read_text(), re.M)
        say("Saved context: " + " | ".join(f"{k}: {v.strip()[:120]}" for k, v in digest) + ". Run /sdlc:load to resume.")
        lines = context.read_text().count("\n")
        if lines > 40:
            say(f"Saved context is {lines} lines (cap 40): /sdlc:save must prune it, it is reloaded in full every session.")
    line = st.tick(state)
    if line:
        say(line)
with contextlib.suppress(Exception):  # an unwritable data folder must change nothing in the session start
    source = event.get("source")  # how often sessions start and why, and what the text costs: a count, never the text
    record.append({"kind": "start", "source": source if source in SOURCES else "unknown", "chars": printed})
