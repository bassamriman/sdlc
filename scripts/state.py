#!/usr/bin/env python3
"""Per-repo session state in .sdlc/state.json: base ref, timebox, phase, last green tree. Python 3.9+."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

PHASES = (("orient", 0.10), ("plan", 0.20), ("build", 0.76), ("wrap", 1.0))
THIN = 0.57
EXCLUDE = (".", ":(exclude).sdlc")
BASE_CANDIDATES = ("origin/HEAD", "origin/main", "origin/master", "main", "master")
BIG_FILE = 2_000_000
TIMEBOX_KEYS = ("started", "budget_min", "phase")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True).stdout


def head_sha(cwd: str | None = None) -> str | None:
    """HEAD's commit, or None on an unborn branch or outside a repo (rev-parse would echo the literal HEAD)."""
    out = subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=Path(cwd or "."), capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else None


def root(cwd: str | None = None) -> Path:
    """The repository top: the nearest folder holding .git (a directory, or the file a worktree has). Walks up instead of starting git, which cost half a hook's time."""
    base = Path(cwd or ".").resolve()
    if not base.is_dir():
        raise FileNotFoundError(f"no such directory: {base}")  # as starting git there did: a gate that cannot look must not open
    return next((d for d in (base, *base.parents) if (d / ".git").exists()), base)


def path(cwd: str | None = None) -> Path:
    return root(cwd) / ".sdlc" / "state.json"


DEFINITION = "sdlc.check.json"  # tracked at the repo root: what "green" means; .sdlc/stack.json only for repos without one


def definition_file(r: Path) -> Path:
    tracked = r / DEFINITION
    return tracked if tracked.exists() else r / ".sdlc" / "stack.json"


def one_group(pattern: object) -> bool:
    try:
        return isinstance(pattern, str) and re.compile(pattern).groups == 1
    except re.error:
        return False


def time_limits(value: object) -> bool:
    """timeout_s: one positive number of seconds, or an object from step name to one."""
    limits = value.values() if isinstance(value, dict) else [value]
    return all(type(v) in (int, float) and 0 < v < float("inf") for v in limits)


def definition(r: Path) -> dict | str:
    """The check definition, or the line to print when it cannot be used."""
    target = definition_file(r)
    name = target.relative_to(r).as_posix()
    if not target.exists():
        return f"no {name}: run /sdlc:init"
    fix = "fix it" if target.name == DEFINITION else "fix it or delete it and run /sdlc:init"
    try:
        found = json.loads(target.read_text())
    except (OSError, ValueError) as exc:
        return f"malformed {name} ({exc}): {fix}"
    shaped = isinstance(found, dict) and isinstance(found.get("check", []), list) and all(isinstance(found.get(k, {}), dict) for k in ("commands", "ratchet", "count"))
    shaped = shaped and all(isinstance(step, str) for step in found.get("check", []))
    shaped = shaped and isinstance(found.get("unavailable", {}), dict) and all(one_group(p) for p in found.get("count", {}).values())
    if not shaped:
        return f"malformed {name} (check is a list; commands, ratchet and count are objects; each count is a regex with one group): {fix}"
    if not time_limits(found.get("timeout_s", 1)):
        return f"malformed {name} (timeout_s is a positive number of seconds, or an object from step name to one): {fix}"
    land, commands = found.get("land", []), found.get("commands", {})
    if not (isinstance(land, list) and all(isinstance(step, str) and commands.get(step) for step in land)):
        return f"malformed {name} (land is a list of step names that each have a command): {fix}"
    return found


DEFINING = ("check", "commands", "ratchet", "count", "budgets", "perf_timeout_s", "mode", "unavailable")  # the keys that change what "green" means


def fingerprint(found: dict) -> str:
    """`land` counts only where a definition has one, so a definition without it keeps the record it had."""
    keys = DEFINING + (("land",) if "land" in found else ())
    return hashlib.sha1(json.dumps({k: found.get(k) for k in keys}, sort_keys=True).encode()).hexdigest()


def load(cwd: str | None = None) -> dict:
    try:
        return json.loads(path(cwd).read_text())
    except (OSError, ValueError):
        return {}


def exclude_file(r: Path) -> Path:
    """info/exclude of the repository; a linked worktree (.git is a file) shares the one in its main repository."""
    git_dir = r / ".git"
    if git_dir.is_file():
        git_dir = r / git_dir.read_text().partition(":")[2].strip()
        common = git_dir / "commondir"
        if common.is_file():
            git_dir = (git_dir / common.read_text().strip()).resolve()
    return git_dir / "info" / "exclude"


def exclude_from_git(r: Path) -> None:
    exclude = exclude_file(r)
    if not exclude.parent.exists():
        return
    text = exclude.read_text() if exclude.exists() else ""
    if ".sdlc/" not in text:
        exclude.write_text(text.rstrip("\n") + "\n.sdlc/\n")


def save(state: dict, cwd: str | None = None) -> None:
    p = path(cwd)
    p.parent.mkdir(exist_ok=True)
    exclude_from_git(p.parent.parent)
    p.write_text(json.dumps(state, indent=2))


def changed_paths(r: Path) -> list[str]:
    """Paths with uncommitted changes, NUL-separated so non-ASCII, spaces and quotes survive; a rename yields its new name."""
    entries, names, i = git(r, "-c", "core.quotepath=off", "status", "--porcelain=v1", "-z", "-uall", "--", *EXCLUDE).split("\0"), [], 0
    while i < len(entries):
        entry = entries[i]
        if entry:
            names.append(entry[3:])
            if entry[0] in "RC":
                i += 1
        i += 1
    return sorted(names)


def file_digest(f: Path) -> bytes:
    """Content for ordinary files; size plus mtime for big ones, so an in-place edit still changes the hash."""
    try:
        stat = f.stat()
        return f.read_bytes() if stat.st_size < BIG_FILE else f"{stat.st_size}:{stat.st_mtime_ns}".encode()
    except OSError:
        return b"gone"


def tree_hash(cwd: str | None = None) -> str:
    r = root(cwd)
    digest = hashlib.sha1()
    for name in changed_paths(r):
        digest.update(name.encode())
        digest.update(file_digest(r / name))
    return digest.hexdigest()


def base_ref(r: Path) -> tuple[str, str] | None:
    for ref in BASE_CANDIDATES:
        out = subprocess.run(["git", "merge-base", "HEAD", ref], cwd=r, capture_output=True, text=True)
        if out.returncode == 0:
            return git(r, "rev-parse", "--abbrev-ref", ref).strip() or ref, out.stdout.strip()
    return None


def tick(state: dict) -> str | None:
    started, budget = state.get("started"), state.get("budget_min")
    if not started or not budget:
        return None
    elapsed = (time.time() - started) / 60
    if elapsed > 2 * budget:
        return None
    phase = state.get("phase", "orient")
    limit = next((budget * frac for name, frac in PHASES if name == phase), budget)
    flag = " BEHIND: cut scope, ship the thin version" if elapsed > limit else ""
    lines = [f"[timebox] {elapsed:.0f}/{budget}m, phase {phase} (due {limit:.0f}m){flag}"]
    if phase == "build" and THIN * budget <= elapsed <= limit:
        lines.append(f"[timebox] thin working version was due at {THIN * budget:.0f}m: ship it before polishing")
    return "\n".join(lines)


def record_base(state: dict) -> dict:
    found = base_ref(root())
    return {**state, "base_ref": found[0], "base_sha": found[1]} if found else state


SKILL_PHASE = {"sdlc:orient": "orient", "sdlc:clarify": "plan", "sdlc:plan": "plan", "sdlc:red": "build", "sdlc:step": "build", "sdlc:wrap": "wrap"}


def phase_hook() -> int:
    """PostToolUse on Skill: the skill that ran sets the timebox phase, so no skill has to call `state.py phase`."""
    event = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    phase = SKILL_PHASE.get(str(event.get("tool_input", {}).get("skill", "")))
    cwd = event.get("cwd")
    if phase and (root(cwd) / ".sdlc").exists():
        state = load(cwd)
        if state.get("phase") != phase:
            save({**state, "phase": phase}, cwd)
    return 0


STATUSES = ("not-started", "in-progress", "blocked", "pr-open", "done")


def set_status(args: list[str]) -> int:
    """`status <value> [--pr <url|none>]`: rewrite only the Status and PR fields of .sdlc/context.md, tell the orchestrator and the
    usage log what the saving hook would have; /sdlc:save stays for the full snapshot."""
    import gates

    if not args or args[0] not in [*STATUSES, *(f"blocked:{g}" for g in gates.ACTIONS)]:
        print(f"usage: state.py status {'|'.join(STATUSES)}|blocked:<gate> [--pr <url|none>]", file=sys.stderr)
        return 2
    status, pr = args[0], None
    if "--pr" in args[1:]:
        at = args.index("--pr") + 1
        if at >= len(args):
            print("state.py status: --pr needs a url or none", file=sys.stderr)
            return 2
        pr = args[at]
    file = root() / ".sdlc" / "context.md"
    text = file.read_text() if file.exists() else "# Saved context\n**Status**: not-started\n**PR**: none\n"
    text = re.sub(r"(?m)^(\*\*Status\*\*:?[ \t]*)[^\n]*", lambda m: f"{m.group(1)}{status}", text, count=1) if re.search(r"(?m)^\*\*Status\*\*", text) else f"**Status**: {status}\n" + text
    if pr:
        if re.search(r"\*\*PR\*\*:?[ \t]*[^\n]*", text):
            text = re.sub(r"(\*\*PR\*\*:?[ \t]*)[^\n]*", lambda m: f"{m.group(1)}{pr}", text, count=1)
        else:
            text = text.replace("**Next**", f"**PR**: {pr}\n**Next**", 1) if "**Next**" in text else text.rstrip("\n") + f"\n**PR**: {pr}\n"
    file.parent.mkdir(exist_ok=True)
    file.write_text(text)
    current_pr = re.search(r"\*\*PR\*\*:?[ \t]*([^*\n]+)", text)
    shown_pr = (current_pr.group(1).strip() if current_pr else "") or "none"
    import notify
    import record
    try:
        record.on_status(status, shown_pr)
    except Exception:  # telemetry never breaks the report
        pass
    try:
        if notify.notify(f"status {status}; pr {shown_pr}") and (line := notify.ring_orchestrator()):
            print(line)
    except Exception as exc:  # the saved line is the truth; a failed report must not undo it
        print(f"state.py status: saved, but the orchestrator was not told ({exc})", file=sys.stderr)
    print(f"status {status}; pr {shown_pr}")
    return 0


CONTEXT_LINES = {"branch": "Branch", "base": "Base", "pr": "PR", "uncommitted": "Uncommitted", "next": "Next"}
CONTEXT_SECTIONS = {"progress": "Progress", "decisions": "Decisions", "references": "References", "open-questions": "Open questions"}
NEW_CONTEXT = "# Saved context\n**Status**: not-started\n"


def with_line(text: str, key: str, value: str) -> str:
    """Replace one `**Key**: value`, leaving any field that shares its line; add it above the sections when absent."""
    found = re.search(rf"(\*\*{key}\*\*:?[ \t]*)[^\n]*?(?=[ \t]+\*\*|[ \t]*$)", text, re.M)
    if found:
        return text[:found.end(1)] + value + text[found.end():]
    head, mark, rest = text.partition("\n## ")
    return head.rstrip("\n") + f"\n**{key}**: {value}\n" + mark + rest


def with_section(text: str, title: str, body: str) -> str:
    block = f"## {title}\n{body.strip()}\n"
    found = re.search(rf"^## {title}[ \t]*\n.*?(?=^## |\Z)", text, re.M | re.S)
    if found:
        return text[:found.start()] + block + text[found.end():]
    return text.rstrip("\n") + "\n" + block


def set_context(args: list[str]) -> int:
    """`context set <field> <value|->`: rewrite one field of .sdlc/context.md, so a save needs no hand-written file."""
    field, words = (args[1], args[2:]) if len(args) > 2 and args[0] == "set" else ("", [])
    value = sys.stdin.read() if words == ["-"] else " ".join(words)
    if field == "status":
        return set_status([value])
    if field not in CONTEXT_LINES and field not in CONTEXT_SECTIONS:
        print(f"usage: state.py context set status|{'|'.join([*CONTEXT_LINES, *CONTEXT_SECTIONS])} <value|->", file=sys.stderr)
        return 2
    file = root() / ".sdlc" / "context.md"
    text = file.read_text() if file.exists() else NEW_CONTEXT
    one_line = " ".join(value.split())
    updated = with_line(text, CONTEXT_LINES[field], one_line) if field in CONTEXT_LINES else with_section(text, CONTEXT_SECTIONS[field], value)
    file.parent.mkdir(exist_ok=True)
    exclude_from_git(file.parent.parent)
    file.write_text(updated)
    print(f"{field} saved")
    return 0


TRANSITIONS = {
    "start": lambda s, a: {**s, "started": time.time(), "budget_min": int(a[0]), "phase": "orient"},
    "stop": lambda s, a: {k: v for k, v in s.items() if k not in TIMEBOX_KEYS},
    "phase": lambda s, a: {**s, "phase": a[0]},
    "base": lambda s, a: record_base(s),
    "set": lambda s, a: s if a[0] in RECORDS else {**s, a[0]: a[1]},
    "unset": lambda s, a: {k: v for k, v in s.items() if k not in a},
}

RECORDS = ("checked_hash", "checked_base", "checked_definition", "checked_steps", "reviewed_head", "reviewed_tree")  # attestations: written by mark_checked and record_review only, never by the CLI an agent can type


def mark_checked(cwd: str | None = None, *, definition: str, steps: dict) -> None:
    """Called by check.py once every step of that definition passed on this exact tree."""
    state = load(cwd)
    save({**state, "checked_hash": tree_hash(cwd), "checked_base": base_tip(state, cwd), "checked_definition": definition, "checked_steps": steps}, cwd)


def base_tip(state: dict, cwd: str | None = None) -> str | None:
    """The commit the recorded base ref points at now, so a check is bound to the base it ran against."""
    ref = state.get("base_ref")
    out = subprocess.run(["git", "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], cwd=root(cwd), capture_output=True, text=True) if ref else None
    return out.stdout.strip() if out and out.returncode == 0 else None


def record_review(cwd: str | None = None) -> None:
    """Called by the SubagentStop hook (reviewrec.py) when a reviewer finishes: bound to HEAD and the uncommitted tree."""
    save({**load(cwd), "reviewed_head": head_sha(cwd), "reviewed_tree": tree_hash(cwd)}, cwd)


def main(argv: list[str]) -> int:
    cmd, args = (argv[1] if len(argv) > 1 else "show"), argv[2:]
    if cmd == "hook":
        return phase_hook()
    if cmd == "status":
        return set_status(args)
    if cmd == "context":
        return set_context(args)
    state = load()
    if cmd in TRANSITIONS:
        save(TRANSITIONS[cmd](state, args))
    elif cmd == "tick":
        line = tick(state)
        if line:
            print(line)
    else:
        print(json.dumps(state, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
