#!/usr/bin/env python3
"""SubagentStop hook: when a reviewer agent finishes, record the review bound to HEAD and the uncommitted tree. This is the only writer of the review record."""
from __future__ import annotations

import json
import sys
import time

import events
import hooktime
import state as st


def main() -> int:
    began = time.perf_counter()
    event = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    agent_type = str(event.get("agent_type", ""))
    if agent_type.rsplit(":", 1)[-1] == "reviewer":
        st.record_review(event.get("cwd"))
        # key names only, to learn what this event carries; written after the review and never able to undo it
        events.row("review-keys", event.get("cwd"), agent_type=agent_type[:events.REASON_MAX], keys=sorted(event))
    hooktime.write_row("SubagentStop", "", event.get("session_id"), (time.perf_counter() - began) * 1000, {})
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # a failing hook records nothing, so the review gate stays closed
        sys.exit(0)
