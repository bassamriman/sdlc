#!/usr/bin/env python3
"""Mechanical part of /sdlc:init: write .sdlc/stack.json from the best pack, exclude .sdlc from git, record the base, start a timebox when minutes are given."""
from __future__ import annotations

import json
import re
import shutil
import sys

import check
import detect
import state as st

RUNNERS = (("uv run ruff ", "uvx ruff "), ("uv run ty ", "uvx ty "))  # the runner form of a tool the project environment lacks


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


def first_startable(root, command: str) -> tuple[str, str, int | None]:
    """The command, or its runner form, that starts here; with its verdict and findings count on this tree."""
    forms = [command] + [new + command[len(old):] for old, new in RUNNERS if command.startswith(old)]
    for form in forms:
        verdict, _, count = check.measure(form, root)
        if verdict != "missing":
            return form, verdict, count
    return command, "missing", None


def on_base(root) -> bool:
    """No uncommitted change and no commit over the base; a repo with no known base is judged by its changes alone."""
    base = st.base_ref(root)
    return not st.changed_paths(root) and (base is None or base[1] == st.head_sha(str(root)))


def probe(root, stack: dict, candidates: dict) -> dict:
    """Run each candidate on the tree as it is. One that cannot start is not written (its step is listed as unavailable, and
    check holds it red); one red on the untouched base is ratcheted at its count."""
    untouched = on_base(root)  # findings in the session's own edits or commits are never a baseline
    commands, ratchet, unavailable = dict(stack.get("commands", {})), dict(stack.get("ratchet", {})), {}
    with check.check_slot():
        for name, candidate in candidates.items():
            command, verdict, count = first_startable(root, candidate)
            commands[name] = None if verdict == "missing" else command
            if verdict == "missing":
                unavailable[name] = candidate
            elif verdict == "fail" and count is not None and untouched:
                ratchet[name] = count
    return {**stack, "commands": commands, "ratchet": ratchet, "unavailable": unavailable}


def candidates(stack: dict) -> dict:
    return {name: stack["commands"][name] for name in stack.get("check", []) if stack.get("commands", {}).get(name)}


def write_stack(root, pack: dict) -> dict:
    target = root / ".sdlc" / "stack.json"
    target.parent.mkdir(exist_ok=True)
    if target.exists():
        kept = json.loads(target.read_text())
        if not kept.get("unavailable"):
            return kept
        pack = probe(root, kept, kept["unavailable"])
    else:
        pack = settle_generic(root, pack)
        if not (root / st.DEFINITION).exists():
            pack = probe(root, pack, candidates(pack))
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
                      "ratchet": stack.get("ratchet", {}), "unavailable": stack.get("unavailable", {}),
                      "definition": st.definition_file(root).relative_to(root).as_posix(), "base": state.get("base_ref"), "timebox_min": state.get("budget_min"),
                      "tools_missing": [t for t in ("gh", "uv", "pnpm", "make") if not shutil.which(t)]}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
