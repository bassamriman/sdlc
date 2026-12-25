"""Which command is exactly one gated action, in a shape safe to approve. guard.py answers allow only for these, so anything not spelled here
stays with Claude Code's own judgement. A fleet session only: the branch, base and gates come from fleet.json. Python 3.9+."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import NamedTuple

import shellread

FLEET_PY = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fleet.py"))
QUOTED = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")
SHELL_SYNTAX = re.compile(r"[;&|<>(){}\\*?\[\]~]")  # unquoted, these chain, redirect or expand: not one plain command
NAME = re.compile(r"[\w.-]+")
COMMIT = re.compile(r"[0-9a-f]{40}")
PUSH_FLAGS = {"-u", "--set-upstream", "-q", "--quiet", "--delete"}
CREATE_VALUES = {"--title": "title", "-t": "title", "--body": "body", "-b": "body", "--body-file": "file", "-F": "file",
                 "--base": "base", "-B": "base", "--head": "head", "-H": "head"}
MERGE_FLAGS = {"--merge", "--squash", "--rebase", "-m", "-s", "-r", "--delete-branch", "-d"}
FLEET_VERBS = {"launch", "relaunch", "reset", "rename", "orchestrate", "up", "wake", "fanout", "retire", "prune"}


def tokens_of(command: str) -> list[str] | None:
    """The words of a single plain command; None for a chain, a substitution, a variable or anything the shell would expand."""
    text = command.strip()
    me = os.environ.get("SDLC_AGENT_NAME", "")
    if NAME.fullmatch(me):
        text = text.replace("$SDLC_AGENT_NAME", me)  # set by the launcher, never by the command; the pr skill retires itself with it
    if "$" in text or "`" in text or "\n" in text or SHELL_SYNTAX.search(QUOTED.sub("", text)):
        return None
    try:
        words = shlex.split(text)
    except ValueError:
        return None
    return None if not words or any(w.startswith("=") for w in words) else words


class Refs(NamedTuple):
    own: str | None  # this agent's branch; the orchestrator has none of its own
    base: str


def fleet_refs() -> Refs:
    fleet = json.loads((Path(os.environ["SDLC_FLEET_ROOT"]) / ".sdlc" / "fleet.json").read_text())
    me = os.environ.get("SDLC_AGENT_NAME")
    own = next((a.get("branch") for a in fleet.get("agents", []) if a.get("name") == me), None)
    base = fleet.get("base", "main")
    return Refs(own if own != base else None, base)


def in_workspace(folder: str) -> bool:
    workspace = os.environ.get("SDLC_AGENT_WORKSPACE")
    return bool(workspace) and (os.path.realpath(folder) + os.sep).startswith(os.path.realpath(workspace) + os.sep)


def publish_target() -> str:
    """The one remote this agent publishes to: the real remote its clone was given, else origin."""
    from fleet_launch import publish_remote  # only a push needs it

    root = Path(os.environ["SDLC_FLEET_ROOT"])
    me = os.environ.get("SDLC_AGENT_NAME")
    agent = next(a for a in json.loads((root / ".sdlc" / "fleet.json").read_text())["agents"] if a.get("name") == me)
    found = publish_remote(root, agent)
    return found[0] if found else "origin"


def push_actions(args: list[str], own: str) -> list[str] | None:
    """`git push [-u] <remote> <own>`, or `git push <remote> --delete <own>`. No forced push is ever approved."""
    flags = [a for a in args if a.startswith("-")]
    words = [a for a in args if not a.startswith("-")]
    if any(f not in PUSH_FLAGS for f in flags) or words != [publish_target(), own]:
        return None
    return ["branch_delete"] if "--delete" in flags else ["push"]


def git_actions(words: list[str], cwd: str, refs: Refs) -> list[str] | None:
    args, (own, base) = words[1:], refs
    if args[:1] == ["-C"] and len(args) > 2:
        cwd, args = os.path.join(cwd, args[1]), args[2:]
    if not args or not own or not in_workspace(cwd):
        return None
    if args[0] == "push":
        return push_actions(args[1:], own)
    if args[0] == "branch" and len(args) == 3 and args[1] in ("-d", "-D", "--delete") and args[2] not in (base, "main", "master"):
        return ["branch_delete"]
    return None


def create_actions(args: list[str], refs: Refs) -> list[str] | None:
    rest, (own, base) = list(args), refs
    while rest:
        flag, _, value = rest.pop(0).partition("=")
        if flag in ("--draft", "--fill") and not value:
            continue
        kind = CREATE_VALUES.get(flag)
        if not kind or not (value or rest):
            return None
        value = value or rest.pop(0)
        if (kind == "head" and value != own) or (kind == "base" and value != base) or (kind == "file" and (value.startswith(("/", "~")) or ".." in value)):
            return None
    return ["pr"]


def own_pull_request(words: list[str], cwd: str, refs: Refs) -> bool:
    """An agent merges the PR of the branch it is on, its own; the orchestrator merges a PR given by the URL of a repository in the fleet."""
    if refs.own:
        current = subprocess.run(["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True).stdout.strip()
        return not words and current == refs.own
    if os.environ.get("SDLC_AGENT_NAME") != "orchestrator" or len(words) != 1:
        return False
    found = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/\d+", words[0])
    agents = json.loads((Path(os.environ["SDLC_FLEET_ROOT"]) / ".sdlc" / "fleet.json").read_text())["agents"]
    slugs = {re.sub(r"\.git$", "", a["repo"]).replace(":", "/").split("github.com/")[-1] for a in agents if a.get("repo")}
    return bool(found) and found.group(1) in slugs


def without_head_pin(args: list[str]) -> list[str] | None:
    """The arguments less `--match-head-commit <40 hex>`, which only narrows a merge; None when its value is anything else."""
    kept, rest = [], iter(args)
    for arg in rest:
        flag, joined, value = arg.partition("=")
        if flag != "--match-head-commit":
            kept.append(arg)
        elif not COMMIT.fullmatch(value if joined else next(rest, "")):
            return None
    return kept


def merge_actions(given: list[str], cwd: str, refs: Refs) -> list[str] | None:
    args = without_head_pin(given)
    if args is None:
        return None
    words = [a for a in args if not a.startswith("-")]
    if any(a.startswith("-") and a not in MERGE_FLAGS for a in args) or not own_pull_request(words, cwd, refs):
        return None
    return ["merge", "branch_delete"] if {"--delete-branch", "-d"} & set(args) else ["merge"]


def gh_actions(words: list[str], cwd: str, refs: Refs) -> list[str] | None:
    if words[1:2] != ["pr"] or len(words) < 3 or not in_workspace(cwd):
        return None
    if words[2] == "merge":
        return merge_actions(words[3:], cwd, refs)
    return create_actions(words[3:], refs) if words[2] in ("create", "new") and refs.own else None


def fleet_actions(words: list[str], cwd: str) -> list[str] | None:
    """The plugin's own fleet.py, never a file that only shares its name. The text of wake and fanout is free."""
    if len(words) < 3 or os.path.realpath(os.path.join(cwd, words[1])) != FLEET_PY or words[2] not in FLEET_VERBS or "--run" not in words[3:]:
        return None
    verb, args, me = words[2], words[3:], os.environ.get("SDLC_AGENT_NAME")
    if me != "orchestrator" and (verb != "retire" or sorted(args) != sorted([str(me), "--run"])):
        return None  # running the fleet is the orchestrator's; an agent only retires itself, as `/sdlc:pr done` does
    if verb not in ("wake", "fanout") and any(a not in ("--run", "--done", "--delete-clone") and (a.startswith("-") or not NAME.fullmatch(a)) for a in args):
        return None
    if verb == "retire":
        return ["clone_delete" if "--delete-clone" in args else "retire"]
    return [{"prune": "cleanup", "wake": "wake", "fanout": "wake"}.get(verb, "launch")]


def actions(command: str, cwd: str) -> list[str] | None:
    """The gates this command acts under, when it is exactly one gated action; None otherwise."""
    words = tokens_of(command)
    if not words or not os.environ.get("SDLC_FLEET_ROOT"):
        return None
    if words[0] in ("python3", "/usr/bin/python3"):
        return fleet_actions(words, cwd)
    if words[0] == "git":
        return git_actions(words, cwd, fleet_refs())
    return gh_actions(words, cwd, fleet_refs()) if words[0] == "gh" else None


FORCE_OPTIONS = ("--force", "--force-with-lease", "--force-if-includes")
FORCING = re.compile(r"-[a-zA-Z]*f[a-zA-Z]*|\+.+")  # -f, alone or among short flags, and a + before a refspec


def forces(word: str) -> bool:
    if not word.startswith("--"):
        return bool(FORCING.fullmatch(word))
    name = word.partition("=")[0]
    return len(name) >= len("--for") and any(option.startswith(name) for option in FORCE_OPTIONS)  # git takes a prefix


def forcing(push_args: str) -> bool:
    try:
        words = shlex.split(shellread.without_comments(push_args))
    except ValueError:
        words = push_args.split()
    return any(forces(word) for word in words)


def lease_problem(push_args: str) -> str | None:
    """Why no fleet session forces a push, lease or not, and what to do instead. Outside a fleet the push gate asks the human."""
    if not os.environ.get("SDLC_FLEET_ROOT") or not forcing(push_args):
        return None
    own, base = fleet_refs()
    if not own:
        return "sdlc: a session with no fleet branch of its own never force-pushes, with or without a lease"
    return (f"sdlc: no force push here, with or without a lease. Next: git merge origin/{base}, then push normally: "
            f"git push {publish_target()} {own}")
