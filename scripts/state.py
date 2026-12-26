#!/usr/bin/env python3
"""Per-repo session state in .sdlc/state.json: base ref, timebox, phase, last green tree. Python 3.9+."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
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
    limits, steps = found.get("timeout_s"), {*found.get("check", []), *land}
    if isinstance(limits, dict) and (unknown := sorted(set(limits) - steps)):
        return f"malformed {name} (timeout_s names no step of check or land: {', '.join(unknown)}): {fix}"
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


LOCK_WAIT_S = 5


class GitError(RuntimeError):
    """git could not say what the tree is, so nothing may be judged by it."""


class RecordError(OSError):
    """The record was not changed."""


def read_record(p: Path) -> dict:
    """What a change starts from: {} only when there is no file. A file that cannot be read is never replaced."""
    try:
        found = json.loads(p.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise RecordError(f"{p} cannot be read ({exc}): fix or delete it; nothing was recorded") from exc
    if not isinstance(found, dict):
        raise RecordError(f"{p} is not an object: fix or delete it; nothing was recorded")
    return found


def lock(handle, p: Path) -> None:
    deadline = time.monotonic() + LOCK_WAIT_S
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise RecordError(f"another writer held the lock of {p} for {LOCK_WAIT_S}s: nothing was recorded") from None
            time.sleep(0.02)
        else:
            return


def replace(p: Path, text: str) -> None:
    """A reader sees the old file or the new one, never a part of either."""
    handle, temp = tempfile.mkstemp(prefix="state.", suffix=".tmp", dir=p.parent)
    try:
        with os.fdopen(handle, "w") as out:
            out.write(text)
        os.replace(temp, p)
    finally:
        Path(temp).unlink(missing_ok=True)


def update(change: Callable[[dict], dict], cwd: str | None = None) -> None:
    """Every change of the record: read, change and replace under one lock, so two writers keep both their keys."""
    p = path(cwd)
    p.parent.mkdir(exist_ok=True)
    exclude_from_git(p.parent.parent)
    with (p.parent / "state.lock").open("a") as handle:
        lock(handle, p)
        replace(p, json.dumps(change(read_record(p)), indent=2))


def save(state: dict, cwd: str | None = None) -> None:
    update(lambda _: state, cwd)


def status_entries(r: Path) -> tuple[str, list[tuple[str, str]]]:
    """HEAD's commit ("" before the first one), and (path, the path it was renamed or copied from, or "") per uncommitted
    change, NUL-separated so non-ASCII, spaces and quotes survive. One git process gives both."""
    out = subprocess.run(["git", "-c", "core.quotepath=off", "status", "--porcelain=v2", "--branch", "--no-ahead-behind", "-z", "-uall",
                          "--ignore-submodules=none", "--", *EXCLUDE], cwd=r, capture_output=True, text=True, check=False)
    if out.returncode or "# branch.oid " not in out.stdout:
        raise GitError(f"git status failed in {r}: {out.stderr.strip()[:300]}")
    entries = iter(out.stdout.split("\0"))
    head, found = "", []
    for entry in entries:
        kind = entry[:1]
        if entry.startswith("# branch.oid "):
            head = entry.split(" ")[2]
        elif kind == "?":
            found.append((entry[2:], ""))
        elif kind == "1":
            found.append((entry.split(" ", 8)[8], ""))
        elif kind == "2":
            found.append((entry.split(" ", 9)[9], next(entries)))
        elif kind == "u":
            found.append((entry.split(" ", 10)[10], ""))
    return "" if head == "(initial)" else head, found


def changed_paths(r: Path) -> list[str]:
    """Paths with uncommitted changes; a rename yields its new name. None where git cannot say: the tree's own hash, not
    this list, is what a gate rests on."""
    try:
        return sorted(new for new, _ in status_entries(r)[1])
    except GitError:
        return []


def file_digest(f: Path) -> bytes:
    """Content for ordinary files; size plus mtime for big ones, so an in-place edit still changes the hash."""
    try:
        info = f.stat()
        return f.read_bytes() if info.st_size < BIG_FILE else f"{info.st_size}:{info.st_mtime_ns}".encode()
    except OSError:
        return b"gone"


def entry_digest(f: Path) -> str:
    """What a commit of this path would hold: a link's target, a file's exec bit and content, a nested repository's commit and changes."""
    try:
        mode = f.lstat().st_mode
        if stat.S_ISLNK(mode):
            return "link " + os.readlink(f)
    except OSError:
        return "gone"
    if stat.S_ISREG(mode):
        return f"{'exec' if mode & stat.S_IXUSR else 'file'} {hashlib.sha1(file_digest(f)).hexdigest()}"
    if not (f / ".git").exists():
        return "other"
    head, entries = status_entries(f)  # by its commit, not its tree: one git per nested repository that changed
    return "repo " + hash_of((head, digests(f, entries)))


def digests(r: Path, entries: list[tuple[str, str]]) -> dict[str, str]:
    return {name: entry_digest(r / name) for name in sorted({name for entry in entries for name in entry if name})}


def head_tree(r: Path, head: str) -> str:
    """The tree of HEAD's commit. The last green check noted its own, so the commit gate, asked before HEAD moves, starts
    no second git."""
    if not head:
        return ""
    noted = load(str(r)).get("checked_head")
    if isinstance(noted, list) and len(noted) == 2 and noted[0] == head:
        return str(noted[1])
    tree = git(r, "rev-parse", "--verify", "-q", f"{head}^{{tree}}").strip()
    if not tree:
        raise GitError(f"git cannot read the tree of {head} in {r}")
    return tree


def snapshot(cwd: str | None = None) -> tuple[str, dict[str, str]]:
    """The tree as it is now: HEAD's tree and a digest of every path that differs from it. The tree, not the commit, so
    the same content keeps its hash under another commit."""
    r = root(cwd)
    head, entries = status_entries(r)
    return head_tree(r, head), digests(r, entries)


def hash_of(taken: tuple[str, dict[str, str]]) -> str:
    return hashlib.sha1(json.dumps(taken).encode()).hexdigest()


def tree_hash(cwd: str | None = None) -> str:
    """The tree's name. Where git cannot say what the tree is, a value no record holds, so every gate stays closed."""
    try:
        return hash_of(snapshot(cwd))
    except GitError as exc:
        print(f"sdlc: {exc}", file=sys.stderr)
        return f"unreadable {os.urandom(8).hex()}"


TREE_S = 300  # a git call that builds the commit tree; past it, no tree is recorded


def not_committable(r: Path) -> bool:
    """A path differs from what any commit here would hold: a nested repository with changes of its own, or a file git is
    told to overlook."""
    names = [name for entry in status_entries(r)[1] for name in entry if name]
    for name in names:
        if (r / name / ".git").exists():
            out = subprocess.run(["git", "status", "--porcelain", "--ignore-submodules=none"], cwd=r / name, capture_output=True, text=True, check=False)
            if out.returncode or out.stdout:
                return True
    listed = git(r, "ls-files", "-v", "-z").split("\0")
    return any((entry[:1] == "S" or entry[:1].islower()) and os.path.lexists(r / entry[2:]) for entry in listed)


def commit_tree(cwd: str | None = None) -> str | None:
    """The id of the tree a commit of everything would give, so "HEAD's tree was tested" stays one rev-parse after the
    commit. Built with a temporary index and object folder: the repository's own are only read. None when there is no
    such tree (see not_committable) or git refused."""
    r = root(cwd)
    if not_committable(r):
        return None
    index, objects = (r / git(r, "rev-parse", "--git-path", name).strip() for name in ("index", "objects"))
    with tempfile.TemporaryDirectory(prefix="sdlc-tree-") as scratch:
        env = {**os.environ, "GIT_INDEX_FILE": f"{scratch}/index", "GIT_OBJECT_DIRECTORY": f"{scratch}/objects",
               "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(objects)}
        try:
            os.mkdir(env["GIT_OBJECT_DIRECTORY"])
            if index.exists():
                shutil.copy2(index, env["GIT_INDEX_FILE"])  # its time too, or git would trust a stale entry
            added = subprocess.run(["git", "add", "-A"], cwd=r, env=env, capture_output=True, check=False, timeout=TREE_S)
            written = subprocess.run(["git", "write-tree"], cwd=r, env=env, capture_output=True, text=True, check=False, timeout=TREE_S)
        except (OSError, subprocess.TimeoutExpired):
            return None
    return written.stdout.strip() if added.returncode == 0 == written.returncode else None


def differing(cwd: str | None, before: tuple[str, dict[str, str]], after: tuple[str, dict[str, str]]) -> list[str]:
    """The paths that are not what they were: by their digest, and by what another HEAD brought."""
    names = {name for name in {*before[1], *after[1]} if before[1].get(name) != after[1].get(name)}
    if before[0] != after[0] and before[0] and after[0]:
        names |= set(git(root(cwd), "diff", "--name-only", "-z", before[0], after[0]).split("\0")) - {""}
    return sorted(names)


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
        if load(cwd).get("phase") != phase:
            try:
                update(lambda s: {**s, "phase": phase}, cwd)
            except RecordError as exc:
                print(f"sdlc: {exc}", file=sys.stderr)
    return 0


STATUSES = ("not-started", "in-progress", "waiting", "blocked", "pr-open", "done")


def nameable() -> list[str]:
    """Who a session may wait on: the owner, the orchestrator, or another agent of its fleet."""
    fleet_root, me = os.environ.get("SDLC_FLEET_ROOT"), os.environ.get("SDLC_AGENT_NAME")
    if not fleet_root:
        return ["owner"]
    from fleet_core import load_fleet

    return [n for n in ("owner", "orchestrator", *(a["name"] for a in load_fleet(Path(fleet_root))["agents"])) if n != me]


def valid_status(value: str) -> bool:
    """A word of STATUSES, "blocked:<gate>", or "waiting:<who>"; waiting alone names nobody and is refused."""
    import gates

    word, _, joined = value.partition(":")
    if word == "waiting":
        return joined in nameable()
    return value in STATUSES or (word == "blocked" and joined in gates.ACTIONS)


def set_status(args: list[str]) -> int:
    """`status <value> [--reason <text>] [--pr <url|none>]`: rewrite only the Status and PR fields of .sdlc/context.md, tell the orchestrator and the
    usage log what the saving hook would have; /sdlc:save stays for the full snapshot."""
    if not args or not valid_status(args[0]):
        words = "|".join(w for w in STATUSES if w != "waiting")
        print(f"usage: state.py status {words}|blocked:<gate>|waiting:<who> [--reason <text>] [--pr <url|none>]; who is one of {', '.join(nameable())}", file=sys.stderr)
        return 2
    status, pr = args[0], None
    if "--reason" in args[1:]:
        at = args.index("--reason") + 1
        said, after = args[at:at + 1], args[at + 1:at + 2]
        reason = " ".join(said[0].replace("*", "").split())[:200] if said and not said[0].startswith("--") else ""
        if not reason or after not in ([], ["--pr"]) or status.startswith("blocked:"):
            print("state.py status: --reason takes one quoted text, and none beside blocked:<gate>", file=sys.stderr)
            return 2
        status = f"{status} - {reason}"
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
        record.on_status(args[0], shown_pr)  # the word only: a reason is free text
    except Exception:  # telemetry never breaks the report
        pass
    try:
        said = notify.fields_of(text).get("Status", status).strip()  # as the hook words it, so one report is one
        if notify.notify(f"status {said}; pr {shown_pr}") and (line := notify.ring_orchestrator()):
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

RECORDS = ("checked_hash", "checked_base", "checked_definition", "checked_steps", "checked_commit_tree", "checked_head", "reviewed_head", "reviewed_tree")  # attestations: written by mark_checked and record_review only, never by the CLI an agent can type


def mark_checked(cwd: str | None = None, *, definition: str, steps: dict, seen: tuple[str, str | None, str | None] | None = None) -> None:
    """Called by check.py once every step of that definition passed on this exact tree. `seen` is the (tree hash, base tip,
    commit tree) the steps ran on; without it they are read now."""
    tree, base, committed = seen or (tree_hash(cwd), base_tip(load(cwd), cwd), commit_tree(cwd))
    head = head_sha(cwd)
    noted = [head, head_tree(root(cwd), head)] if head else None
    attested = {"checked_hash": tree, "checked_base": base, "checked_commit_tree": committed, "checked_head": noted,
                "checked_definition": definition, "checked_steps": steps}
    update(lambda s: {**s, **attested}, cwd)


def forget_green(taken: tuple[str, dict[str, str]], cwd: str | None = None) -> None:
    """A step failed on this tree: a green record of it, as checked or as what committing all of it gives, no longer stands."""
    if "checked_hash" not in load(cwd):
        return  # nothing recorded: a red run pays for no commit tree
    name, committed = hash_of(taken), commit_tree(cwd)

    def without(state: dict) -> dict:
        if state.get("checked_hash") != name and (not committed or state.get("checked_commit_tree") != committed):
            return state
        return {key: value for key, value in state.items() if key not in RECORDS or not key.startswith("checked_")}

    update(without, cwd)


def base_tip(state: dict, cwd: str | None = None) -> str | None:
    """The commit the recorded base ref points at now, so a check is bound to the base it ran against."""
    ref = state.get("base_ref")
    out = subprocess.run(["git", "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], cwd=root(cwd), capture_output=True, text=True) if ref else None
    return out.stdout.strip() if out and out.returncode == 0 else None


def record_review(cwd: str | None = None) -> None:
    """Called by the SubagentStop hook (reviewrec.py) when a reviewer finishes: bound to HEAD and the uncommitted tree."""
    head = head_sha(cwd)
    attested: dict = {"reviewed_head": head, "reviewed_tree": tree_hash(cwd)}
    if head:
        attested["checked_head"] = [head, head_tree(root(cwd), head)]  # so the PR gate starts no second git either
    try:
        update(lambda s: {**s, **attested}, cwd)
    except RecordError as exc:
        print(f"sdlc: the review was not recorded: {exc}", file=sys.stderr)
        raise


def main(argv: list[str]) -> int:
    cmd, args = (argv[1] if len(argv) > 1 else "show"), argv[2:]
    if cmd == "hook":
        return phase_hook()
    if cmd == "status":
        return set_status(args)
    if cmd == "context":
        return set_context(args)
    if cmd in TRANSITIONS:
        based = record_base({}) if cmd == "base" else None  # asked before the lock: it can take seconds
        try:
            update(lambda s: TRANSITIONS[cmd](s, args) if based is None else {**s, **based})
        except RecordError as exc:
            print(f"sdlc: {exc}", file=sys.stderr)
            return 1
        return 0
    state = load()
    if cmd == "tick":
        line = tick(state)
        if line:
            print(line)
    else:
        print(json.dumps(state, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
