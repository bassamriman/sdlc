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

FLEET_PY = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fleet.py"))
QUOTED = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")
SHELL_SYNTAX = re.compile(r"[;&|<>(){}\\*?\[\]~]")  # unquoted, these chain, redirect or expand: not one plain command
NAME = re.compile(r"[\w.-]+")
LEASE = re.compile(r"--force-with-lease=([^:=]+):([0-9a-f]{7,64})")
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
    """`git push [-u] [--force-with-lease=<own>:<sha>] <remote> <own>`, or `git push <remote> --delete <own>`."""
    flags = [a for a in args if a.startswith("-")]
    words = [a for a in args if not a.startswith("-")]
    leases = [LEASE.fullmatch(f) for f in flags if f not in PUSH_FLAGS]
    if any(not found or found.group(1) != own for found in leases):
        return None
    if len(words) != 2 or words != [publish_target(), own]:
        return None
    return ["branch_delete"] if "--delete" in flags else ["push"]


TARGET_FLAGS = PUSH_FLAGS | {"-d", "-v", "--verbose", "-n", "--dry-run", "--porcelain", "--progress"}  # none of these changes what is pushed where
REDIRECT = re.compile(r"\d*>>?\s*(&\d*|[^\s;|&]*)")


def push_target_problem(prefix: str, push_args: str, folder: str) -> str | None:
    """Why a fleet agent's push is not `git push <publish remote> <own branch>` from its own clone; None when it is. A missing fleet.json has
    no branch to hold anyone to; any other doubt refuses."""
    root = Path(os.environ["SDLC_FLEET_ROOT"])
    if not (root / ".sdlc" / "fleet.json").exists():
        return None
    from fleet_core import repo_dir

    me = os.environ["SDLC_AGENT_NAME"]
    try:
        own = fleet_refs().own
        agent = next((a for a in json.loads((root / ".sdlc" / "fleet.json").read_text())["agents"] if a.get("name") == me), None)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return "sdlc: fleet.json cannot be read, so there is no own branch to hold this push to; tell the orchestrator"
    if not own or not agent:
        return f"sdlc: {me} has no branch of its own in fleet.json, so it pushes nothing; tell the orchestrator"
    remote = publish_target()
    problem = f"sdlc: a fleet agent pushes only its own branch to its publish remote. From your clone, on its own: git push {remote} {own}"
    if re.search(r"(^|\s)(-c|--git-dir|--work-tree)[\s=]|\b(GIT_\w+|HOME|XDG_CONFIG_HOME)=", prefix):
        return problem
    for found in re.findall(r"""\s-C\s+("[^"]*"|'[^']*'|\S+)""", prefix):
        folder = os.path.join(folder, os.path.expanduser(found.strip("\"'")))
    if "$" in folder or "`" in folder or common_dir(folder) != common_dir(str(repo_dir(root, agent))):
        return problem
    line = push_args.replace("\\\n", " ").split("\n")[0]
    try:
        words = shlex.split(REDIRECT.sub(" ", line).rstrip(" )}"))
    except ValueError:
        return problem
    flags = [w.split("=")[0] for w in words if w.startswith("-")]
    targets = [w for w in words if not w.startswith("-")]
    if any(f not in TARGET_FLAGS and not FORCING.fullmatch(f) for f in flags) or len(targets) != 2 or targets[0] != remote:
        return problem
    source, colon, destination = targets[1].partition(":")
    destination = destination if colon else source
    mine = (own, f"refs/heads/{own}")
    return None if destination in mine and source in (*mine, "HEAD" if colon else own, "") else problem


def common_dir(folder: str) -> str | None:
    got = subprocess.run(["git", "-C", folder, "rev-parse", "--git-common-dir"], capture_output=True, text=True) if os.path.isdir(folder) else None
    return os.path.realpath(os.path.join(folder, got.stdout.strip())) if got and got.returncode == 0 else None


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


def merge_actions(args: list[str], cwd: str, refs: Refs) -> list[str] | None:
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


LEASE_FORM = "git push --force-with-lease={own}:<sha of origin/{own} before the rebase> <remote> {own}"
FORCING = re.compile(r"--fo[a-z-]*(=.*)?")  # git accepts any unambiguous prefix of a long option


def forcing(push_args: str) -> bool:
    try:
        words = shlex.split(push_args)
    except ValueError:
        words = push_args.split()
    return any(FORCING.fullmatch(w) for w in words)


def lease_problem(command: str, push_args: str, cwd: str) -> str | None:
    """Why this forced push is not the sanctioned one: an agent may rewrite its own fleet branch, and no session without one rewrites anything."""
    if not os.environ.get("SDLC_FLEET_ROOT") or not forcing(push_args):
        return None
    own = fleet_refs().own
    if not own:
        return "sdlc: a session with no fleet branch of its own never force-pushes, with or without a lease"
    if actions(command, cwd) == ["push"] and LEASE.search(command):
        return None
    return (f"sdlc: after a push, merge the base into {own} and push without force (never rebase a pushed branch). The only force push "
            f"that passes here is, on its own: {LEASE_FORM.format(own=own)}")
