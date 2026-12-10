#!/usr/bin/env python3
"""SubagentStop hook: when a reviewer agent finishes, record the review bound to HEAD and the uncommitted tree. This is the only writer of the review record."""
from __future__ import annotations

import json
import sys

import state as st


def main() -> int:
    event = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    if str(event.get("agent_type", "")).rsplit(":", 1)[-1] == "reviewer":
        st.record_review(event.get("cwd"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # a failing hook records nothing, so the review gate stays closed
        sys.exit(0)
