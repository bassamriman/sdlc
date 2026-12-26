#!/usr/bin/env python3
"""PostToolUse(Bash): after `gh pr create`, record the PR URL in .sdlc/state.json. Fails open."""
from __future__ import annotations

import json
import re
import sys

PR_URL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")


def main() -> int:
    event = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    command = event.get("tool_input", {}).get("command", "")
    if "gh" not in command or "pr" not in command:  # PR_ACTION needs both words, and the guard is slow to load
        return 0
    import guard
    import notify
    import record
    import state as st

    created = guard.PR_ACTION.search(command)  # the same forms the PR gate judges: gh pr create|new, gh -R x, env gh
    if created and created.group("verb") != "merge":
        found = PR_URL.search(json.dumps(event.get("tool_response", "")))
        if found:
            refused = st.main(["state.py", "set", "pr_url", found.group(0)])
            ring: list = []
            notify.notify(f"pr opened {found.group(0)}", ring)
            try:
                record.on_pr(found.group(0))
            except Exception:  # telemetry never breaks the PR record
                pass
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                                     "additionalContext": "\n".join([f"sdlc: PR {found.group(0)} was not recorded; /sdlc:save it before ending." if refused else f"sdlc: recorded PR {found.group(0)}; /sdlc:save before ending.", *ring])}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
