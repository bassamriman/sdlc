"""What a fleet agent may push and merge, judged command by command as the shell would run them: its own branch, to its publish remote, from its
own clone; and a PR merge only when merge_by says agent. A push that cannot be read this way is refused. Python 3.9+."""
from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path
from typing import NamedTuple

import allow
import gates
import shellread

FLAGS = allow.PUSH_FLAGS | {"-d", "-v", "--verbose", "-n", "--dry-run", "--porcelain", "--progress"}  # none changes what is pushed where
REDIRECT = re.compile(r"\d*>>?\s*(&\d*|[^\s;|&]*)")
VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--exec-path", "-R", "--repo"}
API_MERGE = re.compile(r"pulls/[^/\s]+/merge|mergePullRequest|enablePullRequestAutoMerge")
PLUMBING = ({"send-pack", "http-push"}, {("subtree", "push"), ("lfs", "push")})  # push without saying `git push`
GH_COMMANDS = {"alias", "api", "attestation", "auth", "browse", "cache", "co", "codespace", "completion", "config",
               "extension", "gist", "gpg-key", "help", "issue", "label", "org", "pr", "project", "release",
               "repo", "ruleset", "run", "search", "secret", "ssh-key", "status", "variable", "version", "workflow",
               "accessibility", "agent-task", "discussion", "ext", "extensions", "licenses", "preview", "skill"}
ENVIRONMENT = re.compile(r"(?:^|[;&|\n]\s*)(?:export|declare|typeset|set\s+-a)\b|\bGIT_\w+=")  # what a later push in the line would inherit
PIPED_TO_SHELL = re.compile(r"\|\s*(?:\S*/)?(?:ba|z|da)?sh\b(?!\s+[^-\s])|\bsource\s+/dev/stdin")
SPEAKS = {"echo", "printf", "grep", "rg", "ag"}  # their words are text, not a command
# built into every git for many years, so no alias can stand in for them: git ignores one with their name
COMMON_BUILTINS = """add am apply archive blame branch bundle cat-file check-attr check-ignore checkout cherry cherry-pick clean clone
    commit commit-tree config count-objects describe diff diff-files diff-index diff-tree fetch for-each-ref format-patch fsck gc grep
    hash-object init log ls-files ls-remote ls-tree merge merge-base merge-file merge-tree mv name-rev notes prune pull range-diff
    read-tree rebase reflog remote repack replace reset restore rev-list rev-parse revert rm shortlog show show-ref stash status
    switch symbolic-ref tag update-index update-ref var verify-commit verify-tag version worktree write-tree"""
BUILTINS = frozenset(COMMON_BUILTINS.split())
LOOKUP_S = 10  # a lookup cut short raises, which refuses: no answer would read as "no such setting"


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
        named = shellread.AT_COMMAND.match(shown)
        at = named.end() if named else 0
        code = shellread.SHELL_CODE.match(shown, at)
        if code:
            for inner in shellread.quoted_words(segment[code.end():]) or [segment[code.end():]]:
                found += calls(inner, folder, True)
            continue
        try:
            words = shlex.split(REDIRECT.sub(" ", shellread.without_comments(segment[at:])).rstrip(" )}"))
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
    import subprocess

    got = subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True, check=False, timeout=LOOKUP_S)
    return got.stdout.strip() if got.returncode == 0 else None


def pushes_as(subcommand: str, folder: str) -> bool:
    """Whether this git subcommand pushes, following aliases of aliases; one that never settles counts as a push."""
    for _ in range(5):
        if subcommand == "push" or subcommand in PLUMBING[0]:
            return True
        if subcommand in BUILTINS:
            return False
        alias = read(folder, "config", "--get", f"alias.{subcommand}")
        if not alias:
            return False
        if alias.startswith("!"):
            return "push" in alias
        subcommand = alias.split()[0]
    return True


def hidden_push(command: str, found: list) -> bool:
    """A push handed to something else to run: piped into a shell, inline code, or a program this does not know."""
    text = shellread.without_heredocs(command)[0]
    if PIPED_TO_SHELL.search(shellread.mask(text)) and re.search(r"\bgit\b[\s\S]*\bpush\b", command):
        return True
    for call in found:
        program, rest = os.path.basename(call.words[0]), [os.path.basename(w) for w in call.words[1:]]
        if shellread.INLINE_CODE.match(call.words[0] + " " + " ".join(call.words[1:2])) and re.search(r"\bgit\b.*\bpush\b", " ".join(call.words)):
            return True
        if program != "git" and program not in SPEAKS and "git" in rest and "push" in rest[rest.index("git"):]:
            return True
    return False


def push_of(call: Call) -> tuple | None:
    """(global options, push arguments, folder) when this call pushes, through an alias too."""
    if os.path.basename(call.words[0]) != "git":
        return None
    options, rest = split_options(call.words[1:])
    folder = call.folder
    for at, value in enumerate(options[1:]):
        if options[at] == "-C" and folder:
            folder = os.path.join(folder, os.path.expanduser(value))
    if not rest:
        return None
    here = folder if folder and os.path.isdir(folder) else call.folder or "."
    inline = any(o.startswith("alias.") and "push" in o for o in options)
    if tuple(rest[:2]) not in PLUMBING[1] and not inline and not pushes_as(rest[0], here):
        return None
    return options, rest[1:] if rest[0] == "push" else None, folder


def push_problem(command: str, cwd: str) -> str | None:
    found = calls(command, cwd)
    pushes = [(c, p) for c in found for p in [push_of(c)] if p]
    hidden = hidden_push(command, found)
    if not pushes and not hidden:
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
    if hidden or ENVIRONMENT.search(shellread.mask(command)):
        return problem + " (run it directly, with no exported or GIT_ variables)"
    clone = os.path.realpath(str(repo_dir(root, agent)))
    for call, (options, args, folder) in pushes:
        top = read(folder, "rev-parse", "--show-toplevel") if folder else None
        if call.nested or call.before or args is None or any(o.startswith("-") and o != "-C" for o in options):
            return problem
        if not top or os.path.realpath(top) != clone or not own_target(args, remote, own, read(folder, "rev-parse", "--abbrev-ref", "HEAD")):
            return problem
        if any(read(folder, "config", "--get-all", f"remote.{remote}.{key}") for key in ("push", "pushurl", "mirror")):
            return problem + f" (remote.{remote} has a push, pushurl or mirror setting that would redirect it: tell the orchestrator)"
    return None


def own_target(args: list, remote: str, own: str, head: str | None) -> bool:
    flags = [w.split("=")[0] for w in args if w.startswith("-")]
    targets = [w for w in args if not w.startswith("-")]
    if any(f not in FLAGS for f in flags) or len(targets) != 2 or targets[0] != remote:
        return False
    source, colon, destination = targets[1].partition(":")
    mine = (own, f"refs/heads/{own}")
    return source in (*mine, "HEAD", "") and destination in mine if colon else source in mine or (source == "HEAD" and head == own)


def gh_words(call: Call) -> list:
    """The plain words of a gh command, without -R and its value; empty for another program."""
    if os.path.basename(call.words[0]) != "gh":
        return []
    plain, skip = [], False
    for word in call.words[1:]:
        if not skip and not word.startswith("-"):
            plain.append(word)
        skip = word in ("-R", "--repo")
    return plain


def unknown_command(plain: list) -> bool:
    """An alias or an extension can merge under any name."""
    runs_extension = plain[:1] in (["extension"], ["extensions"], ["ext"]) and plain[1:2] == ["exec"]
    return bool(plain) and (plain[0] not in GH_COMMANDS or runs_extension)


def merges(call: Call) -> bool:
    plain = gh_words(call)
    return plain[:2] == ["pr", "merge"] or (plain[:1] == ["api"] and bool(API_MERGE.search(" ".join(call.words))))


def merge_problem(command: str, cwd: str) -> str | None:
    found = calls(command, cwd)
    merging, unknown = any(merges(c) for c in found), [gh_words(c) for c in found if unknown_command(gh_words(c))]
    if not (merging or unknown) or gates.live_merge_by() == "agent":
        return None
    if not merging:
        return (f"sdlc: gh {' '.join(unknown[0][:2])} is not a gh command this knows; an alias or extension could merge, and the orchestrator "
                "merges in this fleet. Use the gh command it stands for")
    return ("sdlc: the orchestrator merges in this fleet (merge_by in fleet.json): leave the PR ready, run "
            f"python3 {Path(__file__).with_name('state.py')} status pr-open, and tell the orchestrator on the bus")


VALUED = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}
EVERY_BRANCH = ("--all", "--mirror", "--branches")


def refspecs_of(args: list) -> list:
    """What a push names after the remote."""
    words, rest = [], iter(args)
    for arg in rest:
        if arg in VALUED:
            next(rest, None)
        elif not arg.startswith("-"):
            words.append(arg)
    return words if any(a.startswith("--repo") for a in args) else words[1:]


def reaches_base(spec: str, base: str, head: str | None) -> bool:
    """Whether this refspec may write the base branch; one that cannot be told may."""
    source, colon, destination = spec.lstrip("+").partition(":")
    name = destination if colon else source
    if name in ("HEAD", "@"):
        name = head or ""
    name = name.removeprefix("refs/").removeprefix("heads/")
    return not name or "*" in name or "$" in name or name.lower() == base.lower()


def plain_push_reaches_base(folder: str | None, base: str, head: str | None) -> bool:
    """With no refspec git decides: the branch checked out, where it tracks, and what the configuration adds."""
    if not folder or not head or head == base:
        return True
    if read(folder, "config", "--get", "push.default") == "matching":
        return True
    if read(folder, "config", "--get-regexp", r"^remote\..*\.(push|mirror)$"):
        return True
    return (read(folder, "rev-parse", "--abbrev-ref", "@{push}") or "").endswith(f"/{base}")


def writes_base(call: Call, push: tuple, base: str) -> bool:
    options, args, folder = push
    if args is None:
        return True  # an alias or plumbing: where it pushes is not on the line
    if any(a.startswith("--") and len(a) > 3 and any(o.startswith(a) for o in EVERY_BRANCH) for a in args):
        return True
    folder = None if "GIT_" in call.before or any(o.startswith("-") and o != "-C" for o in options) else folder
    head = read(folder, "rev-parse", "--abbrev-ref", "HEAD") if folder else None
    specs = refspecs_of(args)
    if specs:
        return any(reaches_base(spec, base, head) for spec in specs)
    return "--tags" not in args and plain_push_reaches_base(folder, base, head)


def base_problem(command: str, cwd: str) -> str | None:
    """Why the orchestrator may not run this push: it writes the base branch, or may."""
    found = calls(command, cwd)
    pushed = [(c, p) for c in found for p in [push_of(c)] if p]
    hidden = hidden_push(command, found)
    if not pushed and not hidden:
        return None
    try:
        base = allow.fleet_refs().base
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return "sdlc: fleet.json cannot be read, so the base branch is unknown; no push until it can"
    if (hidden and re.search(rf"\b{re.escape(base)}\b", command)) or any(writes_base(c, p, base) for c, p in pushed):
        return (f"sdlc: the orchestrator does not push to {base}: it changes through a pull request. "
                "Next: push a branch by name (git push <remote> <branch>) and open the PR")
    return None


def problem(command: str, cwd: str) -> str | None:
    """Why a fleet session may not run this push or merge; None outside a fleet."""
    if gates.agent_session():
        return push_problem(command, cwd) or merge_problem(command, cwd)
    orchestrating = os.environ.get("SDLC_FLEET_ROOT") and os.environ.get("SDLC_AGENT_NAME") == "orchestrator"
    return base_problem(command, cwd) if orchestrating else None
