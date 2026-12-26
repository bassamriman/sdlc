#!/usr/bin/env python3
"""PreCompact: stdout becomes the compaction instructions. Keep what resuming a slice needs, and say a fleet session's rules
again: its brief, its gates, its open questions and its next step."""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

import hooktime
import state as st

KEEP = ("Preserve verbatim: the active slice and its failing test name, the plan's remaining slices, decisions made and "
        "their reasons, open questions, the base ref, and the single next command. Drop tool output and superseded diffs. "
        "If .sdlc/context.md is stale, say so first so the user can run /sdlc:save.")


def fleet_rules(root: Path) -> str:
    """Empty outside a fleet session."""
    workspace, fleet_root = os.environ.get("SDLC_AGENT_WORKSPACE"), os.environ.get("SDLC_FLEET_ROOT")
    if not workspace or not fleet_root:
        return ""
    import decisions
    import gates

    brief, context = Path(workspace) / "BRIEF.md", root / ".sdlc" / "context.md"
    found = re.search(r"^\*\*Next\*\*:?[ \t]*(.+)$", context.read_text(errors="replace"), re.MULTILINE) if context.exists() else None
    chosen = gates.live()
    shown = ",".join(f"{k}={v}" for k, v in chosen.items()) if chosen else os.environ.get("SDLC_GATES", "default")
    try:
        mine = [q for q in decisions.open_questions(Path(fleet_root)) if q["by"] == os.environ.get("SDLC_AGENT_NAME")]
        asked = "; ".join(f"#{int(q['n'])} {decisions.clean(q['question'], 200)} (recommended {q['recommended']}; meanwhile {decisions.clean(q['meanwhile'], 120)})" for q in mine) or "none"
    except decisions.Damaged:
        asked = "the record could not be read"
    lines = ["Also keep these fleet rules in the summary, as written:",
             f"- brief: {brief}" if brief.exists() else "- you are the orchestrator: run /sdlc:orchestrate",
             f"- gates: {shown}", f"- your open questions: {asked}",
             f"- next step: {' '.join(found.group(1).split())[:300] if found else '/sdlc:load'}",  # its own words: a link or bracket is part of the step
             f"- never wait for a person: ask with python3 {Path(__file__).with_name('fleet.py')} ask; never assume what cannot be undone."]
    return "\n".join(lines)


def main() -> int:
    began = time.perf_counter()
    event = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    root = st.root(event.get("cwd"))
    try:
        rules = fleet_rules(root)
    except Exception as error:  # noqa: BLE001 - a hook never stops the compaction
        rules = f"Fleet rules could not be read ({type(error).__name__}): read your BRIEF.md again."
    if rules or (root / ".sdlc" / "stack.json").exists():
        print("\n".join(filter(None, (KEEP, rules))))
    hooktime.write_row("PreCompact", "", event.get("session_id"), (time.perf_counter() - began) * 1000, {})
    return 0


if __name__ == "__main__":
    sys.exit(main())
