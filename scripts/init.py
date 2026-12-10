#!/usr/bin/env python3
"""Mechanical part of /sdlc:init: write .sdlc/stack.json from the best pack, exclude .sdlc from git, record the base, start a timebox when minutes are given."""
from __future__ import annotations

import json
import re
import shutil
import sys

import detect
import state as st


def runnable_command(root) -> str | None:
    """The one command a repo with no recognised stack declares for its tests: a Makefile `test` target."""
    makefile = root / "Makefile"
    return "make test" if makefile.exists() and re.search(r"^test:", makefile.read_text(), re.M) else None


def settle_generic(root, pack: dict) -> dict:
    """An unrecognised repo ends init with one runnable command, or with mode docs-only said out loud (never a silent 'nothing ran')."""
    if pack.get("pack") != "generic":
        return pack
    if command := runnable_command(root):
        return {**pack, "commands": {**pack.get("commands", {}), "test": command}}
    return {**pack, "mode": "docs-only"}


def write_stack(root, pack: dict) -> dict:
    target = root / ".sdlc" / "stack.json"
    target.parent.mkdir(exist_ok=True)
    if target.exists():
        return json.loads(target.read_text())
    pack = settle_generic(root, pack)
    target.write_text(json.dumps(pack, indent=2) + "\n")
    return pack


def main(argv: list[str]) -> int:
    root = st.root()
    stack = write_stack(root, detect.best_pack(root))
    st.exclude_from_git(root)
    st.main(["state.py", "base"])
    minutes = next((a for a in argv if a.isdigit()), None)
    if minutes:
        st.main(["state.py", "start", minutes])
    state = st.load()
    print(json.dumps({"pack": stack.get("pack"), "mode": stack.get("mode", "runnable"), "check": stack.get("check"), "commands": stack.get("commands"),
                      "base": state.get("base_ref"), "timebox_min": state.get("budget_min"),
                      "tools_missing": [t for t in ("gh", "uv", "pnpm", "make") if not shutil.which(t)]}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
