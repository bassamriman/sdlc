"""What a fleet agent may push and merge, judged command by command as the shell would run them: its own branch, to its publish remote, from its
own clone; and a PR merge only when merge_by says agent. A push that cannot be read this way is refused. Python 3.9+."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import NamedTuple

import allow
import gates
import shellread

FLAGS = allow.PUSH_FLAGS | {"-d", "-v", "--verbose", "-n", "--dry-run", "--porcelain", "--progress"}  # none changes what is pushed where
REDIRECT = re.compile(r"\d*>>?\s*(&\d*|[^\s;|&]*)")
VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--exec-path", "-R", "--repo"}
API_MERGE = re.compile(r"pulls/[^/\s]+/merge|mergePullRequest|enablePullRequestAutoMerge")


class Call(NamedTuple):
    words: list  # from the program name on
    before: str  # wrappers and variable assignments ahead of it
    folder: str | None  # None when the line moves somewhere this cannot follow
    nested: bool  # inside sh -c, eval or a substitution
    line: str


def calls(command: str, cwd: str | None, nested: bool = False) -> list:
    text = shellread.without_heredocs(command.replace("\\\n", " "))[0]
    found, folder = [], cwd
    for segment, shown in shellread.segments(text):
        at = shellread.AT_COMMAND.match(shown).end()
        code = shellread.SHELL_CODE.match(shown, at)
        if code:
            for inner in shellread.quoted_words(segment[code.end():]) or [segment[code.end():]]:
                found += calls(inner, folder, True)
            continue
        try:
            words = shlex.split(REDIRECT.sub(" ", segment[at:]).rstrip(" )}"), comments=True)
        except ValueError:
            words = segment[at:].split()
        if not words:
            continue
        if words[0] in ("cd", "pushd", "popd"):
            plain = words[0] == "cd" and len(words) == 2 and folder and not segment.lstrip().startswith("(") and not re.search(r"[$`]", words[1])
            folder = os.path.join(folder, os.path.expanduser(words[1])) if plain else None
            continue
        found.append(Call(words, segment[:at].strip(), folder, nested, segment))
    for inner in shellread.substitutions(text):
        found += calls(inner, folder, True)
    return found


def split_options(words: list) -> tuple:
    """(global options, the rest from the subcommand on)."""
    at = 0
    while at < len(words) and words[at].startswith("-"):
        at += 2 if words[at] in VALUE_OPTIONS else 1
    return words[:at], words[at:]


def read(folder: str, *args: str) -> str | None:
    if not os.path.isdir(folder):
        return None
    got = subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True)
    return got.stdout.strip() if got.returncode == 0 else None


def push_of(call: Call) -> tuple | None:
    """(global options, push arguments, folder) when this call pushes, through an alias too."""
    if os.path.basename(call.words[0]) != "git":
        return None
    options, rest = split_options(call.words[1:])
    folder = call.folder
    for flag, value in zip(options, options[1:]):
        if flag == "-C" and folder:
            folder = os.path.join(folder, os.path.expanduser(value))
    if not rest:
        return None
    alias = "" if rest[0] == "push" else read(folder or ".", "config", "--get", f"alias.{rest[0]}") or ""
    inline = any(o.startswith("alias.") and "push" in o for o in options)
    if rest[0] != "push" and "push" not in alias and not inline:
        return None
    return options, rest[1:] if rest[0] == "push" else None, folder


def push_problem(command: str, cwd: str) -> str | None:
    found = calls(command, cwd)
    pushes = [(c, p) for c in found for p in [push_of(c)] if p]
    if not pushes:
        return None
    try:
        root, me = Path(os.environ["SDLC_FLEET_ROOT"]), os.environ["SDLC_AGENT_NAME"]
        agent = next((a for a in json.loads((root / ".sdlc" / "fleet.json").read_text())["agents"] if a.get("name") == me), None)
        own = allow.fleet_refs().own
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return "sdlc: fleet.json cannot be read, so there is no own branch to hold this push to; tell the orchestrator"
    if not own or not agent:
        return f"sdlc: {me} has no branch of its own in fleet.json, so it pushes nothing; tell the orchestrator"
    from fleet_core import repo_dir

    remote = allow.publish_target()
    problem = f"sdlc: a fleet agent pushes only its own branch to its publish remote. From your clone, on its own: git push {remote} {own}"
    if any(os.path.basename(c.words[0]) == "git" and split_options(c.words[1:])[1][:1] in (["config"], ["remote"]) for c in found):
        return problem + " (not in one command with git config or git remote)"
    clone = os.path.realpath(str(repo_dir(root, agent)))
    for call, (options, args, folder) in pushes:
        top = read(folder, "rev-parse", "--show-toplevel") if folder else None
        if call.nested or call.before or args is None or any(o.startswith("-") and o != "-C" for o in options):
            return problem
        if not top or os.path.realpath(top) != clone or not own_target(args, remote, own):
            return problem
        if any(read(folder, "config", "--get-all", f"remote.{remote}.{key}") for key in ("push", "pushurl", "mirror")):
            return problem + f" (remote.{remote} has a push, pushurl or mirror setting that would redirect it: tell the orchestrator)"
    return None


def own_target(args: list, remote: str, own: str) -> bool:
    flags = [w.split("=")[0] for w in args if w.startswith("-")]
    targets = [w for w in args if not w.startswith("-")]
    if any(f not in FLAGS and not allow.FORCING.fullmatch(f) for f in flags) or len(targets) != 2 or targets[0] != remote:
        return False
    source, colon, destination = targets[1].partition(":")
    mine = (own, f"refs/heads/{own}")
    return source in (*mine, "HEAD", "") and destination in mine if colon else source in mine


def merges(call: Call) -> bool:
    if os.path.basename(call.words[0]) != "gh":
        return False
    plain, skip = [], False
    for word in call.words[1:]:
        if not skip and not word.startswith("-"):
            plain.append(word)
        skip = word in ("-R", "--repo")
    return plain[:2] == ["pr", "merge"] or (plain[:1] == ["api"] and bool(API_MERGE.search(call.line)))


def merge_problem(command: str, cwd: str) -> str | None:
    if not any(merges(c) for c in calls(command, cwd)) or gates.live_merge_by() == "agent":
        return None
    return ("sdlc: the orchestrator merges in this fleet (merge_by in fleet.json): leave the PR ready, run "
            f"python3 {Path(__file__).with_name('state.py')} status pr-open, and tell the orchestrator on the bus")


def problem(command: str, cwd: str) -> str | None:
    """Why a fleet agent may not run this push or merge; None outside an agent session."""
    return (push_problem(command, cwd) or merge_problem(command, cwd)) if gates.agent_session() else None
