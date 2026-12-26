#!/usr/bin/env python3
"""PreToolUse in a fleet agent (SDLC_AGENT_WORKSPACE set): deny edits outside the workspace, ask before any outbound message,
ask before a Bash command that writes or runs git state changes against a path outside the workspace. Inert otherwise."""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import NamedTuple

import fleetenv
import gates
import shellread
from fleetenv import shell_strings

PLUGIN = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)) + os.sep
SYSTEM = ("/usr/", "/bin/", "/sbin/", "/opt/", "/dev/", "/tmp/", "/private/tmp/", PLUGIN)  # Bash may name these; file tools never
TEMP_ROOTS = ("/var/folders/", "/private/var/folders/")  # where the user's own $TMPDIR lies on macOS
PATHS = re.compile(r"(?<![\w.-])(/[\w./@+-]+)(?![\w:])")  # not a /slash:command, not mid-word
RELATIVE = re.compile(r"(?<![\w/.$-])((?:~|\.\.?|\$\{?\w+\}?)(?:/[\w.@+$-]+)*/?)(?![\w:])")
PROTECTED = re.compile(r"/(\.claude/settings(\.local)?\.json|\.git(/|$)|\.sdlc/(state|fleet)\.json$)", re.IGNORECASE)  # these files carry the isolation itself and the check and review records; the macOS disk ignores case


DEFINITIONS = re.compile(r"/(sdlc\.check\.json|\.sdlc/stack\.json)$", re.IGNORECASE)  # what "green" means is not the agent's to change
PROTECTED_NAME = re.compile(r"\.claude\.json|\.git/|\.sdlc/(?:state|fleet)\.json", re.IGNORECASE)  # named by code that writes: these, and Claude's settings below
SETTINGS_NAME = re.compile(r"settings(\.local)?\.json", re.IGNORECASE)
RECORDS = ("decisions.json", "decisions.lock", "decisions.tell.lock")  # in the orchestrator's folder; only `fleet.py ask` and `answer` write them
RECORDS_ROUTE = "sdlc fleet: the decision records are written by fleet.py ask and fleet.py answer only"
PROTECTED_ROUTE = "to re-pin the fleet's settings run fleet.py sync (the orchestrator or the human), never code of your own"


CD = re.compile(r"cd\s+([^\s(){}]+)[\s)}]*$")  # matched at command position; walk() undoes a subshell's cd when it closes
TRUST_RUN = re.compile(r"fleet\.py[\"']?\s+trust\b.*--run", re.S)
TRUST_CODE = re.compile(r"\btrust\.(?:mark|grant|command)\b|\bfrom\s+trust\s+import\b|\bfleet\.(?:main|dispatch)\([^)]*trust")
RUNS_FLEET = re.compile(rf"[\"']?(?:{shellread.INTERPRETER}|\S*fleet\.py)")


MODE: list = [None]  # the session's permission mode, from the hook event


def decide(wanted: str, text: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": gates.decision(MODE[0], wanted),
                                             "permissionDecisionReason": gates.reason(MODE[0], wanted, text)}}))


def inside(path: str, allowed: list[str], *, system_ok: bool = False) -> bool:
    real = os.path.realpath(path)
    real += os.sep  # the allowed folder itself counts, not only what is below it
    return any(real.startswith(prefix) for prefix in allowed) or (system_ok and real.startswith(SYSTEM))


def real_place(path: str) -> bool:
    """A path worth judging: it exists, or its parent does (a file about to be created). A name straight under the root that
    does not exist is a route or a web address in prose, not a place."""
    parent = os.path.dirname(path.rstrip("/"))
    return os.path.exists(path) or bool(parent.strip("/")) and os.path.isdir(parent)


REDIRECT = re.compile(r"(?<![<&\d])(?:\d|&)?>>?\|?(?![>&=])\s*([^\s;&|<>()]+)")  # a file target; `2>&1` duplicates a stream and `>=` compares
VERB = re.compile(r"[\"']?(?:\S*/)?(tee|cp|mv|rm|rsync|install|ln|mkdir|touch|truncate|chmod|chown|sed[\"']?\s+-i|perl[\"']?\s+-p?i)\b")
WORD = re.compile(r"\"[^\"]*\"|'[^']*'|[^\s()]+")
STREAMS = re.compile(r"\d*>&\d*-?|<+\s*[^\s<>]+")
DD_OUT = re.compile(r"\bdd\b.*?\bof=(\S+)")
# each option matches one branch only: two ways to read one make the match exponential
GIT_OPTION = r"(?:-C\s+\S+|--git-dir(?:=|\s+)\S+|--work-tree(?:=|\s+)\S+|-c\s+\S+|(?!(?:-C|-c|--git-dir|--work-tree)(?![\w-]))--?\w[\w-]*(?:=\S+)?)\s+"
GIT_VERBS = ("merge|checkout|switch|reset|rebase|commit|apply|am|cherry-pick|push|branch|worktree|pull|fetch|update-ref|symbolic-ref|"
             "stash|restore|clean|rm|mv|add|revert|config|tag|remote|submodule|update-index|read-tree|reflog|gc|prune|repack")
GIT_WRITE = re.compile(rf"[\"']?(?:\S*/)?git[\"']?\s+((?:{GIT_OPTION})*)({GIT_VERBS})(?![\w-])([^;&|#\n`$()]*)")  # rest stops at the next command or comment
BRANCH_FLAGS = {"-a", "-r", "-v", "-vv", "--all", "--remotes", "--verbose"}  # list modifiers: read-only alone, but they do not force list mode
BRANCH_LISTS = {"-l", "--list", "--show-current", "--contains", "--no-contains", "--merged", "--no-merged"}  # these force list mode
BRANCH_WRITES = re.compile(r"^(-[a-zA-Z]*[dDmMcCfu]|--(delete|move|copy|force|set-upstream-to|unset-upstream|edit-description|track|no-track)\b)")
GIT_PLACE = re.compile(r"(?:(?<!\S)-C\s+|--git-dir(?:=|\s+)|--work-tree(?:=|\s+))(\S+)")
CONFIG_CHANGES = {"--unset", "--unset-all", "--add", "--replace-all", "--remove-section", "--rename-section", "--edit", "-e"}
CONFIG_READS = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l"}
TAG_CHANGES = {"-d", "-f", "-a", "-s", "-m", "-u", "-F", "--delete", "--force", "--annotate", "--sign", "--message", "--file"}
TAG_LISTS = {"-l", "--list", "--contains", "--no-contains", "--points-at", "--merged", "--no-merged", "-v", "--verify"}
FIRST_WORD_READS = {"worktree": (["list"],), "remote": ([], ["show"], ["get-url"]), "submodule": ([], ["status"], ["summary"])}


def branch_lists(words: list[str]) -> bool:
    """git branch only lists when it names no branch or asks for a list, and carries no flag that changes a branch."""
    if any(BRANCH_WRITES.match(w) for w in words):
        return False
    flags = [w.split("=", 1)[0] for w in words if w.startswith("-")]
    if any(f not in BRANCH_FLAGS | BRANCH_LISTS for f in flags):
        return False  # an option that takes a value (--format, --sort) could hide a branch name: judge it a write
    return len(flags) == len(words) or any(f in BRANCH_LISTS for f in flags)


def config_reads(flags: set, operands: list) -> bool:
    if flags & CONFIG_CHANGES:
        return False
    if flags & CONFIG_READS or operands[:1] in (["get"], ["list"]):
        return True
    return len(operands) == 1 and operands[0] not in ("edit", "set", "unset")  # `git config user.name` prints it


FETCH_FLAGS = {  # none writes past the remote refs or runs a program; any other flag, or an abbreviation, counts as a write
    "--all", "--prune", "--tags", "--no-tags", "--quiet", "--verbose", "--dry-run", "--force", "--progress", "--no-progress", "--multiple",
    "--atomic", "--append", "--jobs", "--recurse-submodules", "--no-recurse-submodules", "--no-auto-gc", "--no-auto-maintenance",
    "--write-fetch-head", "--no-write-fetch-head", "--show-forced-updates", "--no-show-forced-updates", "--porcelain",
}


def fetches_only(words: list[str]) -> bool:
    """A fetch that changes nothing but remote refs, which every worktree shares already."""
    for word in words:
        flag, joined, value = word.partition("=")
        if not word.startswith("-"):
            continue
        if not (flag in FETCH_FLAGS or re.fullmatch(r"-[qvptnfa46j]+\d*", word) or flag == "--refmap" and joined and remote_only(value)):
            return False
    operands = [w for w in words if not w.startswith("-")]
    return "tag" not in operands[1:] and all(remote_only(spec) for spec in operands[1:])


def remote_only(refspec: str) -> bool:
    destination = refspec.partition(":")[2]
    return not destination or destination.startswith("refs/remotes/")


def git_read_only(verb: str, rest: str) -> bool:
    """The forms of a git command that only read. Anything else stays a write: fail closed."""
    if verb == "fetch":
        return fetches_only(shell_words(rest))
    words = re.sub(r"\d*>>?\s*\S+|\d*>", " ", rest).split()
    flags = {w.split("=", 1)[0] for w in words if w.startswith("-")}
    operands = [w for w in words if not w.startswith("-")]
    if verb == "branch":
        return branch_lists(words)
    if verb == "config":
        return config_reads(flags, operands)
    if verb == "stash":
        return words[:1] in (["list"], ["show"], ["create"])
    if verb in FIRST_WORD_READS:
        return (words if verb == "worktree" else operands)[:1] in FIRST_WORD_READS[verb]
    if verb == "tag":
        return not flags & TAG_CHANGES and (not operands or bool(flags & TAG_LISTS) or any(f.startswith("-n") for f in flags))
    if verb == "clean":
        return any(f == "--dry-run" or re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", f) for f in flags)
    if verb == "symbolic-ref":
        return len(operands) == 1 and not flags & {"-d", "--delete"}
    return verb == "reflog" and operands[:1] not in (["expire"], ["delete"], ["drop"])


def resolve(token: str, cwd: str) -> str:
    token = os.path.expandvars(os.path.expanduser(token.strip("'\"")))
    return token if token.startswith("/") or "$" in token else os.path.join(cwd, token)


def segment_paths(segment: str, cwd: str) -> list[str]:
    found = list(PATHS.findall(segment)) + [resolve(t, cwd) for t in RELATIVE.findall(segment)]
    return [p if p.startswith("/") or "$" in p else os.path.join(cwd, p) for p in found]


def redirect_targets(segment: str, shown: str, cwd: str) -> list[str]:
    return [resolve(segment[m.start(1):m.end(1)], cwd) for m in REDIRECT.finditer(shown)]


def shell_words(text: str) -> list[str]:
    """The words of one simple command, redirects left out."""
    text = shellread.without_comments(text)
    for sign in (REDIRECT, STREAMS):  # found in the masked text: a sign inside quotes is part of a word
        for found in reversed(list(sign.finditer(shellread.mask(text)))):
            text = text[:found.start()] + " " + text[found.end():]
    text = text.rstrip(" )}")
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def worktree_path(words: list[str]) -> str | None:
    """Where `git worktree add` creates the new tree."""
    rest = iter(words[1:] if words[:1] == ["add"] else [])
    for word in rest:
        if word in ("-b", "-B", "--reason"):
            next(rest, None)
        elif not word.startswith("-"):
            return word
    return None


def beyond_repository(verb: str, words: list[str], repo: str) -> list[str]:
    """What a git write changes besides the repository it runs in."""
    if verb == "worktree":
        path = worktree_path(words)
        return [resolve(path, repo)] if path else []
    if verb != "config":
        return []
    named = [words[i + 1] for i, w in enumerate(words[:-1]) if w in ("--file", "-f")]
    named += [w.partition("=")[2] for w in words if w.startswith("--file=")]
    named += ["~/.gitconfig"] if {"--global", "--system"} & set(words) else []
    return [resolve(n, repo) for n in named]


SOURCE_VERBS = frozenset({"merge", "checkout", "switch", "reset", "rebase", "commit", "apply", "am", "cherry-pick", "push", "branch", "worktree"})


class OtherRepository(str):
    """A repository written by a git verb that edits no source file of this one."""


def git_rest(segment: str, git: re.Match) -> str:
    """The text after the verb. A fetch is read to the end of its command, so a refspec built from names is still seen."""
    return segment[git.start(3):] if git.group(2) == "fetch" else segment[git.start(3):git.end(3)]


def git_targets(segment: str, git: re.Match | None, cwd: str) -> list[str]:
    """The repository a git write at command position changes; `git` matched the masked segment, so its words are read back from the original."""
    if not git or git_read_only(git.group(2), git_rest(segment, git)):
        return []
    places = [resolve(p, cwd) for p in GIT_PLACE.findall(segment[git.start(1):git.end(1)])] or [cwd]
    if git.group(2) in SOURCE_VERBS:
        return places
    return [OtherRepository(p) for p in places if "$" not in p]  # a name the line does not set says nothing about where


def command_targets(segment: str, shown: str, cwd: str) -> list[str]:
    """What one simple command writes: redirect files, every path given to a write verb, dd's output, a git write's repository,
    what the code handed to a shell writes, and the paths of interpreter code that shows a write."""
    at = shellread.AT_COMMAND.match(shown).end()
    targets = redirect_targets(segment, shown, cwd) + git_targets(segment, GIT_WRITE.match(shown, at), cwd)
    targets += [resolve(segment[m.start(1):m.end(1)], cwd) for m in DD_OUT.finditer(shown)]
    if VERB.match(shown, at):
        targets += segment_paths(REDIRECT.sub(" ", segment), cwd)
    elif shellread.SHELL_CODE.match(shown, at):
        code = shellread.SHELL_CODE.match(shown, at).end()
        for inner in shellread.quoted_words(segment[code:]) or [segment[code:]]:
            targets += write_targets(inner, cwd)
    elif shellread.INLINE_CODE.match(shown, at) and shellread.WRITE_SIGN.search(segment):
        targets += segment_paths(segment[at:], cwd)
    return targets


def walk(line: str, cwd: str, separators: re.Pattern = shellread.SEPARATOR):
    """(segment, masked segment, folder it runs in) for every simple command but cd; a cd inside ( ) ends with its subshell."""
    outer: list[str] = []
    for segment, shown in shellread.segments(line, separators):
        opens = re.match(r"[\s(]*", shown).group(0).count("(")
        outer += [cwd] * opens
        moved = CD.match(segment, shellread.AT_COMMAND.match(shown).end())
        if moved:
            cwd = resolve(moved.group(1), cwd)
        else:
            yield segment, shown, cwd
        for _ in range(shown.count(")") - (shown.count("(") - opens)):
            cwd = outer.pop() if outer else cwd


def written_names(segment: str, shown: str) -> list[str]:
    """The words a redirect or write verb writes to: a copy writes its last word, and sed, perl, chmod and chown take a script or mode first."""
    names = [segment[m.start(1):m.end(1)] for m in REDIRECT.finditer(shown)]
    verb = VERB.match(shown, shellread.AT_COMMAND.match(shown).end())
    if not verb:
        return names
    words = [w for w in WORD.findall(REDIRECT.sub(" ", segment[verb.end():])) if not w.startswith("-")]
    command = verb.group(1).split()[0].strip("\"'")
    if command in ("cp", "ln", "rsync", "install"):
        return names + words[-1:]
    return names + (words[1:] if command in ("sed", "perl", "chmod", "chown") else words)


def writes_files(segment: str, shown: str) -> bool:
    """A relative name is written, here or in what this command hands to a shell: it lands in the folder the command runs in."""
    if any(not name.lstrip("\"'").startswith(("/", "~", "$")) for name in written_names(segment, shown)):
        return True
    return any(line_writes(inner) for inner in shell_strings(segment, shown) + shellread.substitutions(segment))


def line_writes(command: str) -> bool:
    return any(writes_files(segment, shown) for segment, shown in shellread.segments(shellread.without_heredocs(command)[0]))


# A line is narrowed to what it writes only when the whole of it has one of four exact shapes: one copy, one `sed -i`, a
# heredoc fed to a script file, or readers that redirect into the temp folder. Every other line is judged in full
PLAIN_NAME = re.compile(r"(?:~(?=/))?[\w./@%+=:,^-]+")
GLOB = re.compile(r"(?!.*(?:^|/)\.[^/]*[*?\[])[\w./@%+=:,^-]*/[\w./@%+=:,^*?\[\]-]*")  # under a folder, never matching hidden files
CONTROL_FOLDERS = {".git", ".claude", ".sdlc"}
CONTROL = re.compile(r"\.claude|\.git(?![\w-])|\.sdlc|settings(?:\.local)?\.json|sdlc\.check\.json", re.IGNORECASE)
LIBRARY = re.compile(r"lib/python|site-packages|/manage\.py$", re.IGNORECASE)
HARMLESS = {"ls", "cat", "head", "tail", "grep", "wc", "echo", "pwd", "true"}  # none changes a variable, a folder or a file
SAFE_OPTIONS = {  # options of a copy that take no value, write nothing else and leave every source as it is
    "cp": re.compile(r"-[afinprRvLPHXc]+"),
    "rsync": re.compile(r"-[avzrhnqculptgoDP]+|--(?:delete|verbose|archive|recursive|dry-run)"),
    "install": re.compile(r"-[Ccpv]+"),
}


def straight(name: str, base: str) -> str | None:
    """The absolute path `name` means from `base`, only when it climbs nowhere and passes through no link."""
    path = os.path.join(base, os.path.expanduser(name))
    landed = os.path.normpath(path)
    return landed if ".." not in path.split("/") and os.path.realpath(path) == landed else None


def plain_target(word: str, folder: str) -> str | None:
    name = shellread.unquoted(word)
    path = straight(name, folder) if PLAIN_NAME.fullmatch(name) else None
    return path if path and (os.path.exists(path) or os.path.isdir(os.path.dirname(path))) else None


def risky_tree(folder: str, limit: int = 2000) -> bool:
    """A link or a control folder at or below this one; a tree too large to look through counts as holding one."""
    seen = 0
    for base, folders, files in os.walk(folder):
        seen += len(folders) + len(files)
        names = folders + files
        if seen > limit or CONTROL_FOLDERS & {n.lower() for n in names} or any(os.path.islink(os.path.join(base, n)) for n in names):
            return True
    return False


def lands_elsewhere(sources: list[str], folder: str, *, recursive: bool) -> bool:
    """A copy into this existing folder could write through a link, or over a clone's own control files."""
    if recursive:
        return risky_tree(folder)
    if any(re.search(r"[*?\[]", s) for s in sources):  # which names arrive is not on the line
        return any(entry.is_symlink() for entry in os.scandir(folder))
    return any(os.path.islink(os.path.join(folder, os.path.basename(shellread.unquoted(s).rstrip("/")))) for s in sources)


def brings_link(source: str, folder: str) -> bool:
    path = os.path.join(folder, os.path.expanduser(shellread.unquoted(source)))
    return os.path.islink(path.rstrip("/")) or os.path.isdir(path) and risky_tree(path)


def writes_through_own_link(options: list[str], sources: list[str], folder: str) -> bool:
    """One copy of several sources can create a link from one and write the next through it."""
    if not any(o.startswith("--") or re.search("[aPRr]", o) for o in options):
        return False
    return any(re.search(r"[*?\[]", s) for s in sources) or len(sources) > 1 and any(brings_link(s, folder) for s in sources)


def copy_targets(words: list[str], folder: str) -> list[str] | None:
    safe = SAFE_OPTIONS[words[0]]
    options = [w for w in words[1:] if w.startswith("-")]
    operands = [w for w in words[1:] if not w.startswith("-")]
    names = [shellread.unquoted(w) for w in operands]
    if len(operands) < 2 or not all(safe.fullmatch(o) for o in options) or any(n.startswith("-") for n in names):
        return None
    if any(words[0] == "rsync" and re.match(r"[^/]*:", n) or re.search(r"[*?\[]", w) and not GLOB.fullmatch(w) for n, w in zip(names, operands)):
        return None  # a remote host, or a pattern that could bring an option or a hidden file
    target = plain_target(operands[-1], folder)
    if writes_through_own_link(options + ["--rsync"] * (words[0] == "rsync"), operands[:-1], folder):
        return None
    recursive = words[0] == "rsync" or any(re.search("[aRr]", o) for o in options)
    if not target or os.path.isdir(target) and lands_elsewhere(operands[:-1], target, recursive=recursive):
        return None
    inside = [os.path.join(target, os.path.basename(n)) for n in names[:-1]] if os.path.isdir(target) else []
    return [target, *(p.rstrip("/") for p in inside)]


def edit_targets(words: list[str], folder: str) -> list[str] | None:
    read = shellread.sed_scripts(words[1:])
    if not read or not all(shellread.only_substitutes(shellread.unquoted(s)) for s in read[0]):
        return None
    targets = [plain_target(f, folder) for f in read[1]]
    return targets if all(targets) else None


def into_temp(commands: list) -> bool:
    """Readers whose only redirects go to a plain name in the user's own temp folder, outside the fleet."""
    value = os.environ.get("TMPDIR", "")
    temp = os.path.join(os.path.realpath(value), "") if value else ""
    if not temp.startswith(TEMP_ROOTS) or temp in TEMP_ROOTS:
        return False
    targets = [t for words, found in commands for t in found]
    if not targets or any(words[0] not in HARMLESS for words, _ in commands):
        return False
    paths = [temp + t.strip('"')[len("$TMPDIR/"):] for t in targets if re.fullmatch(shellread.TEMP_WORD, t)]
    return len(paths) == len(targets) and all(os.path.realpath(p) == p and not in_fleet(p) for p in paths)


def in_fleet(path: str) -> bool:
    """Case ignored: the macOS disk ignores it."""
    folders = (os.path.dirname(os.path.realpath(os.environ["SDLC_AGENT_WORKSPACE"])), os.environ.get("SDLC_FLEET_ROOT"))
    held = os.path.join(path, "").lower()
    return any(held.startswith(os.path.join(os.path.realpath(f), "").lower()) for f in folders if f)


def after_cd(line: str, commands: list, cwd: str) -> tuple[str, list] | None:
    """(folder the rest runs in, the rest): one leading `cd <plain existing folder> &&` is followed."""
    words, targets = commands[0]
    if words[0] != "cd":
        return os.path.realpath(cwd), commands
    if len(words) != 2 or targets or len(commands) < 2 or not re.match(r"[ \t]*cd[ \t]+[\w./@+,][\w./@+,-]*[ \t]*&&", line):
        return None
    folder = straight(words[1], os.path.realpath(cwd))
    return (folder, commands[1:]) if folder and os.path.isdir(folder) else None


def in_library(script: str, folder: str) -> bool:
    """An installed module can run its input as code, however its path is spelled."""
    path = os.path.join(folder, shellread.unquoted(script))
    return any(LIBRARY.search(p) for p in (os.path.normpath(path), os.path.realpath(path)))  # as spelled, and past links


def narrowed(command: str, cwd: str) -> list[str] | None:
    """What a line of one of the four shapes writes; None for every other line."""
    if any(c.isspace() and c not in " \t\n" for c in command) or os.environ.get("CDPATH"):
        return None
    fed = shellread.SCRIPT_INPUT.fullmatch(command)
    line = fed["line"] if fed else command.strip("\n")
    commands = shellread.commands_of(line)
    moved = after_cd(line, commands, cwd) if commands else None
    if not moved:
        return None
    folder, commands = moved
    if fed:
        return [] if shellread.script_input(commands, fed) and not in_library(commands[0][0][1], folder) else None
    if into_temp(commands):
        return []
    (words, _), followers = commands[0], commands[1:]
    if any(targets for _, targets in commands) or CONTROL.search(folder) or any(CONTROL.search(w) for w in words):
        return None
    if words[0] in SAFE_OPTIONS and len(followers) < 2 and all(f[0][0] in HARMLESS for f in followers):
        return copy_targets(words, folder)
    return edit_targets(words, folder) if words[0] == "sed" and not followers else None


def write_targets(command: str, cwd: str) -> list[str]:
    """Every path the command writes, simple command by simple command, following `cd` so relative targets resolve where they land."""
    line, codes = shellread.without_heredocs(command)
    targets = [t for inner in shellread.substitutions(line) for t in write_targets(inner, cwd)]
    for _, body in codes:
        written = segment_paths(body, cwd) if shellread.WRITE_SIGN.search(body) else []
        targets += [p for p in written if p.strip("/") or re.search(r"""["']//+["']""", body)]  # bare // is a comment there
    for segment, shown, here in walk(line, cwd):
        targets += command_targets(segment, shown, here)
        if here != cwd and writes_files(segment, shown):
            targets.append(here)
    return targets


WRITE_VERBS = {"cp", "mv", "rm", "rmdir", "unlink", "ln", "rsync", "install", "tee", "truncate", "touch", "mkdir", "chmod", "chown", "sed", "perl", "dd"}
COPIES = {"cp", "mv", "ln", "rsync", "install"}
REMOVES = {"rm", "rmdir", "unlink", "truncate"}
VALUE_FLAGS = {"sed": {"-e", "-f"}, "perl": {"-e", "-E", "-I", "-M"}, "install": {"-m", "-o", "-g"}, "mkdir": {"-m"},
               "touch": {"-d", "-t", "-r"}, "truncate": {"-s", "-r"}, "rsync": {"--exclude", "--include", "--filter", "-f", "-e", "--rsh"}}
INTERNALS = re.compile(r"/(\.git(/|$)|\.claude/settings(\.local)?\.json$|\.sdlc/(state|fleet|stack)\.json$)", re.IGNORECASE)
CONTROL_ITSELF = re.compile(r"/\.(git|claude|sdlc)$", re.IGNORECASE)
MANY = 100
CONTROL_NAMES = {".git", ".claude", ".sdlc", "settings.json", "settings.local.json", "state.json", "fleet.json", "stack.json"}


class Unreadable(Exception):
    """A line that names more than the hook will read: refused."""


READERS = {"grep", "wc", "cat", "stat", "ls", "head", "du", "test", "shasum"}
FIND_ACTS = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}


class Write(NamedTuple):
    path: str  # where it lands
    removes: bool  # it can take away what is there, a whole folder too
    here: str  # the folder the command runs in


def simple_commands(command: str, cwd: str, separators: re.Pattern = shellread.SEPARATOR):
    """(segment, masked segment, folder) for every simple command, those handed to a shell or substituted too."""
    line, _ = shellread.without_heredocs(command)
    for inner in shellread.substitutions(line):
        yield from simple_commands(inner, cwd, separators)
    for segment, shown, here in walk(line, cwd, separators):
        for inner in shell_strings(segment, shown):
            yield from simple_commands(inner, here, separators)
        yield segment, shown, here


def command_start(shown: str) -> int:
    found = shellread.AT_COMMAND.match(shown)  # every part of it is optional, so it matches any text
    return found.end() if found else 0


def command_words(segment: str, shown: str) -> list[str]:
    """The words from the command name on, wrappers and assignments left out."""
    return shell_words(segment[command_start(shown):])


def brace_count(word: str) -> int:
    """How many words the braces of this one make."""
    count = 1
    for found in re.finditer(r"\{([^{}]*,[^{}]*)\}", word):
        count *= found.group(1).count(",") + 1
    return count


def telling(paths: list[str]) -> list[str]:
    """Of very many files only a link, a folder, a control name or a protected place can change the answer, and one more stands
    for the other files of each folder."""
    if len(paths) <= MANY:
        return paths
    first: dict = {}
    for path in paths:
        first.setdefault(os.path.dirname(path), path)
    return [p for p in paths if p == first[os.path.dirname(p)] or os.path.basename(p).lower() in CONTROL_NAMES or INTERNALS.search(p)
            or os.path.islink(p) or os.path.isdir(p)]


def expanded(word: str, here: str) -> list[str]:
    """The paths a word names: braces and patterns as the shell would open them. A variable nobody set is left to the caller."""
    braces = re.search(r"\{([^{}]*,[^{}]*)\}", word)
    if braces:
        if brace_count(word) > MANY:
            raise Unreadable(f"one word names more than {MANY} files through braces; write the command in smaller parts")
        return [p for part in braces.group(1).split(",") for p in expanded(word[:braces.start()] + part + word[braces.end():], here)]
    path = os.path.expandvars(os.path.expanduser(word))
    if not path or "$" in path:
        return []
    path = os.path.join(here, path)
    if not re.search(r"[*?\[]", word):
        return [path]
    import glob  # only a pattern needs it, and every call of the hook would pay for the import

    return telling(glob.glob(path)) or [path]


def landing(path: str, *, follow: bool) -> str:
    """The real place: links on the way are followed, and the last name too when the write goes through it."""
    if follow or os.path.basename(path) in ("", ".", ".."):
        return os.path.realpath(path)
    return os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))


def operands_of(command: str, args: list[str]) -> tuple[list[str], str | None]:
    """(the files the command names, the folder -t names)."""
    found, target, rest = [], None, iter(args)
    for word in rest:
        if word == "--":
            found += list(rest)
        elif command in COPIES - {"rsync"} and word in ("-t", "--target-directory"):
            target = next(rest, None)
        elif command in COPIES - {"rsync"} and word.startswith("--target-directory="):
            target = word.partition("=")[2]
        elif word in VALUE_FLAGS.get(command, ()):
            next(rest, None)
        elif not word.startswith("-") or len(word) == 1:
            found.append(word)
    return [w for w in found if w], target


def script_left_out(command: str, args: list[str], operands: list[str]) -> list[str]:
    """sed, perl, chmod and chown take a script or a mode first; sed and perl write their files only in place."""
    if command in ("sed", "perl"):
        if not any(re.match(r"-(?![MmI])[a-zA-Z0-9]*i|--in-place", w) for w in args):
            return []
        return operands if any(w in ("-e", "-f", "-E") and command == "perl" or w in ("-e", "-f") for w in args) else operands[1:]
    if command in ("chmod", "chown") and not any(re.fullmatch(r"-[rwxXst]+", w) for w in args):
        return operands[1:]
    return operands


def arriving(source: str, folder: str, excluded: set) -> list[str]:
    """The names a copy of this folder's contents brings."""
    from fnmatch import fnmatchcase

    def skipped(name: str) -> bool:
        folder = os.path.isdir(os.path.join(source, name))
        return any(fnmatchcase(f"{name}/" if folder and p.endswith("/") else name, p) for p in excluded)

    names = [n for n in os.listdir(source) if not skipped(n)]
    if len(names) <= MANY:
        return names
    return [names[0], *(n for n in names[1:] if n.lower() in CONTROL_NAMES or os.path.islink(os.path.join(folder, n))
                        or os.path.isdir(os.path.join(source, n)))]


def brings_back(flag: str, value: str) -> bool:
    """An rsync rule that can keep what a later exclude names: an include, or a filter not plainly an exclude."""
    if flag.startswith("--include"):
        return True
    return bool(flag == "--filter" or re.match(r"-[a-zA-Z]*f", flag)) and not value.startswith(("- ", ":- "))


def left_behind(args: list[str]) -> set:
    """The name patterns rsync surely skips: its first matching rule wins, so only excludes ahead of any rule that brings back."""
    named = []
    for at, arg in enumerate(args):
        flag, joined, value = arg.partition("=")
        value = value if joined else "".join(args[at + 1 : at + 2])
        if flag == "--exclude":
            named.append(value.removeprefix("/"))
        elif brings_back(flag, value):
            break
    return {n for n in named if "/" not in n.removesuffix("/")}


def replaces(source: str, landed: str, here: str) -> bool:
    """A folder lands on one that is there, or where it becomes the repository's own control folder."""
    if not os.path.isdir(source):
        return False
    return os.path.lexists(landed) or os.path.dirname(landed) == os.path.realpath(here)


def arrivals(sources: list[str], dest: str, here: str, *, contents: bool, excluded: set) -> list[Write]:
    """Where each copied file lands. A folder copied over a folder can replace what it holds."""
    folder = os.path.realpath(dest)
    if not os.path.isdir(folder):
        return [Write(folder, False, here)]
    found = []
    for source in sources:
        inner = contents and source.endswith("/") or os.path.basename(source) in ("", ".")
        names = arriving(source, folder, excluded) if inner and os.path.isdir(source) else [os.path.basename(source.rstrip("/"))]
        brought = source if inner else os.path.dirname(source)
        landed = [(os.path.join(folder, n), os.path.join(brought, n)) for n in names if n]
        found += [Write(os.path.realpath(to), replaces(of, to, here), here) for to, of in landed]
    return found


def copy_writes(command: str, args: list[str], operands: list[str], target: str | None, here: str) -> list[Write]:
    if target is None:
        if command == "ln" and len(operands) == 1:
            operands = [*operands, "."]
        if len(operands) < 2:
            return []
        *operands, target = operands
    sources = [p for w in operands for p in expanded(w, here)]
    moved = [Write(landing(p, follow=False), True, here) for p in sources] if command == "mv" else []
    swept = command == "rsync" and any(a.startswith("--del") for a in args)
    excluded = left_behind(args) if command == "rsync" else set()
    for dest in expanded(target, here):
        moved += arrivals(sources, dest, here, contents=command in ("cp", "rsync"), excluded=excluded)
        moved += [Write(os.path.realpath(dest), True, here)] if swept else []
    return moved


def verb_writes(words: list[str], here: str) -> list[Write]:
    command, args = os.path.basename(words[0]), words[1:]
    if command not in WRITE_VERBS:
        return []
    if command == "dd":
        return [Write(landing(p, follow=True), False, here) for w in args if w.startswith("of=") for p in expanded(w[3:], here)]
    operands, target = operands_of(command, args)
    if command in COPIES:
        return copy_writes(command, args, operands, target, here)
    named = [p for w in script_left_out(command, args, operands) for p in expanded(w, here)]
    follow = command not in ("rm", "rmdir", "unlink")
    return [Write(landing(p, follow=follow or p.endswith("/")), command in REMOVES, here) for p in named]


def repository_of(options: str, here: str) -> str:
    """Where git's own options put the repository: each -C from the last, unless --git-dir names it. A work tree is not it."""
    for found in re.finditer(r"(?<!\S)-C\s+(\S+)", options):
        here = resolve(found.group(1), here)
    named = re.findall(r"--git-dir(?:=|\s+)(\S+)", options)
    return resolve(named[-1], here) if named else here


def git_reaches(segment: str, shown: str, here: str) -> list[Write]:
    """What a git command writes besides its repository: a new worktree, or a config file outside it."""
    git = GIT_WRITE.match(shown, command_start(shown))
    if not git or git_read_only(git.group(2), git_rest(segment, git)):
        return []
    repo = repository_of(segment[git.start(1):git.end(1)], here)
    reached = beyond_repository(git.group(2), shell_words(segment[git.end(2):]), repo)
    return [Write(os.path.realpath(p), False, here) for p in reached if "$" not in p]


def landed_writes(command: str, cwd: str) -> list[Write]:
    """Every file a redirect or a write verb on this line reaches, by its real place."""
    found = []
    for segment, shown, here in simple_commands(command, cwd):
        found += [Write(os.path.realpath(p), False, here) for name in redirect_targets(segment, shown, here) if "$" not in name
                  for p in expanded(name, here)]
        words = command_words(segment, shown)
        found += (verb_writes(words, here) if words else []) + git_reaches(segment, shown, here)
    return found


def guarded(write: Write, workspace: str) -> bool:
    """A file that carries the isolation, or a removal that would take one with it."""
    if INTERNALS.search(write.path):
        return True
    if not write.removes:
        return False
    here, home = os.path.realpath(write.here), os.path.realpath(workspace)
    holds = here.startswith(home) and (repo_of(here, home) + os.sep).startswith(write.path + os.sep)
    return bool(CONTROL_ITSELF.search(write.path)) or holds


def only_reads_found(words: list[str]) -> bool:
    """Every action of this find runs a reader, by its plain name or from a system folder."""
    acts = [at for at, word in enumerate(words) if word in FIND_ACTS]
    if any(words[at] not in ("-exec", "-execdir", "-ok", "-okdir") for at in acts):
        return False
    run = [words[at + 1] if at + 1 < len(words) else "" for at in acts]
    return all(os.path.basename(w) in READERS and os.path.dirname(w) in ("", "/bin", "/usr/bin") for w in run)


def find_writes(command: str, cwd: str) -> list[Write]:
    """The folders a `find` that deletes or runs commands starts in, and the files it prints into."""
    found = []
    for segment, shown, here in simple_commands(command, cwd, shellread.SIMPLE_END):
        words = command_words(segment, shown)
        if not words or os.path.basename(words[0]) != "find" or not FIND_ACTS & set(words) or only_reads_found(words):
            continue
        rest = words[1:]
        while rest and re.fullmatch(r"-[HLPEXdsx]+|-f", rest[0]):
            rest = rest[1:]
        first = next((i for i, w in enumerate(rest) if w.startswith("-") or w in ("(", "!", ")")), len(rest))
        printed = [rest[i + 1] for i, w in enumerate(rest[:-1]) if w.startswith(("-fprint", "-fls"))]
        found += [Write(os.path.realpath(p), "-delete" in words, here) for w in rest[:first] or ["."] for p in expanded(w, here)]
        found += [Write(os.path.realpath(p), False, here) for w in printed for p in expanded(w, here)]
    return found


def shares_repository(folder: str) -> bool:
    """A linked worktree, or a clone that has one: their stash is a single one."""
    here = os.path.realpath(folder)
    while True:
        dot = os.path.join(here, ".git")
        if os.path.isfile(dot):
            return "/worktrees/" in Path(dot).read_text()
        if os.path.isdir(dot):
            linked = os.path.join(dot, "worktrees")
            return os.path.isdir(linked) and bool(os.listdir(linked))
        if here == os.path.dirname(here):
            return False
        here = os.path.dirname(here)


STASH_REF = re.compile(r"(?:refs/)?stash(?:@\{.*)?")
STASH_KEEPS = {"push", "save", "store", "create", "list", "show"}  # none of them takes or drops an entry; save is the old push


def takes_entry(rest: str) -> bool:
    """Anything but the listed forms: they keep every entry, and apply takes one's own by its object id."""
    words = [w.strip("\"'") for w in re.sub(r"\d*>>?\s*\S+|\d*>", " ", rest).split()]
    if not words or words[0].startswith("-") or words[0] in STASH_KEEPS:  # options alone are a push
        return False
    return words[0] != "apply" or not any(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", w) for w in words[1:])


def loses_stash(verb: str, rest: str) -> bool:
    """`git stash` outside its list, or a ref command that deletes or expires the stash itself."""
    if verb == "stash":
        return takes_entry(rest)
    words = [w.strip("\"'") for w in rest.split()]
    if verb == "update-ref":
        return "refs/stash" in rest or "--stdin" in words
    removes = verb == "reflog" and words[:1] in (["delete"], ["expire"], ["drop"])
    return removes and any(STASH_REF.fullmatch(w) or w == "--all" or "$" in w for w in words[1:])


def takes_shared_stash(command: str, cwd: str) -> bool:
    if not any(word in command for word in ("stash", "reflog", "update-ref")):
        return False
    for segment, shown, here in simple_commands(command, cwd):
        git = GIT_WRITE.match(shown, command_start(shown))
        unread = "$" if git and shown[git.end(3):git.end(3) + 1] in ("$", "`") else ""  # a word the line does not say
        if not git or not loses_stash(git.group(2), segment[git.start(3):git.end(3)] + unread):
            continue
        repo = repository_of(segment[git.start(1):git.end(1)], here)
        if "$" not in repo and shares_repository(repo):
            return True
    return False


def landing_refusal(command: str, allowed: list[str], cwd: str) -> tuple[str, str] | None:
    """(decision, reason) for a write refused by where it lands, however its path was spelled."""
    workspace, question = os.environ["SDLC_AGENT_WORKSPACE"], None
    for write in landed_writes(command, cwd):
        if guarded(write, workspace):
            return "deny", f"sdlc fleet: command writes a protected file (.claude/settings*.json, .git/ or a record): {write.path}"
        place = os.path.dirname(write.path) if os.path.islink(write.path) else write.path  # a link left unfollowed is itself the target
        if os.path.realpath(place).startswith(PLUGIN):
            return "deny", f"sdlc fleet: write into the plugin denied: {write.path}"
        if "$" not in place and not inside(place, allowed, system_ok=True) and os.path.exists("/" + write.path.split("/")[1]):  # else no real place
            question = question or ("ask", f"sdlc fleet: command writes outside the workspace: {write.path}")
    return question


def searched_refusal(command: str, allowed: list[str], cwd: str) -> tuple[str, str] | None:
    """(decision, reason) for a `find` that acts outside the workspace or deletes what carries the isolation."""
    question = None
    for write in find_writes(command, cwd):
        if write.removes and (INTERNALS.search(write.path) or CONTROL_ITSELF.search(write.path)):
            return "deny", f"sdlc fleet: find deletes a protected file: {write.path}"
        if "$" not in write.path and not inside(write.path, allowed, system_ok=True):
            question = question or ("ask", f"sdlc fleet: find deletes or runs commands outside the workspace: {write.path}")
    return question


def segment_targets(text: str, cwd: str) -> list[str]:
    return write_targets(text, cwd)


def code_bodies(command: str, cwd: str) -> list[tuple[str, str]]:
    """(code, folder it runs in) for every piece of interpreter code on the line, inline or fed by a heredoc, however a shell wraps it."""
    line, fed = shellread.without_heredocs(command)
    found = [(body, cwd) for _, body in fed] + [c for inner in shellread.substitutions(line) for c in code_bodies(inner, cwd)]
    for segment, shown, here in walk(line, cwd):
        found += [c for inner in shell_strings(segment, shown) for c in code_bodies(inner, here)]
        at = shellread.AT_COMMAND.match(shown).end()
        found += [(segment[at:], here)] if shellread.INLINE_CODE.match(shown, at) else []
    return found


def writes_protected(code: str, cwd: str) -> bool:
    claude_settings = SETTINGS_NAME.search(code) and ".claude" in (code + cwd).lower()
    writes = shellread.WRITE_SIGN.search(code) or shellread.moves_file(code)
    return bool(writes and (PROTECTED_NAME.search(code) or claude_settings))


def is_record(path: str) -> bool:
    root = os.environ.get("SDLC_FLEET_ROOT")
    if not root:
        return False
    home = os.path.realpath(os.path.join(root, "orchestrator"))
    return os.path.realpath(path).casefold() in {os.path.join(home, name).casefold() for name in RECORDS}  # the macOS disk ignores case


def writes_record(code: str, cwd: str) -> bool:
    named = any(name in code.casefold() for name in RECORDS) and "orchestrator" in (code + cwd).casefold()
    return named and bool(shellread.WRITE_SIGN.search(code) or shellread.moves_file(code))


def grants_trust(command: str, cwd: str) -> bool:
    """Trust is the owner's to give: the line runs `fleet.py trust --run` or the trust module, directly or through a shell or code."""
    if any(TRUST_CODE.search(code) for code, _ in code_bodies(command, cwd)):
        return True
    line, _ = shellread.without_heredocs(command)
    nested = shellread.substitutions(line)
    for segment, shown in shellread.segments(line):
        nested += shell_strings(segment, shown)
        at = shellread.AT_COMMAND.match(shown).end()
        if RUNS_FLEET.match(segment, at) and TRUST_RUN.search(segment[at:]):
            return True
    return any(grants_trust(inner, cwd) for inner in nested)


def recorded_name(meta: Path) -> str | None:
    """The name a subagent was spawned under; an unreadable record names nobody, so that recipient stays gated."""
    try:
        return str(json.loads(meta.read_text()).get("name") or "") or None
    except (OSError, ValueError, AttributeError):
        return None


def own_subagents(event: dict) -> set:
    """Every id and name this session's subagents are recorded under, next to its transcript."""
    transcript = str(event.get("transcript_path") or "")
    folder = Path(transcript[: -len(".jsonl")] if transcript.endswith(".jsonl") else transcript) / "subagents"
    known = set()
    for meta in folder.glob("agent-*.meta.json") if transcript else ():
        known |= {meta.name[len("agent-"):-len(".meta.json")], recorded_name(meta)}
    return known - {None, ""}


def message_decision(tool_input: dict, event: dict) -> None:
    """Talking to its own subagents, or a subagent to its parent, never leaves the session; every other recipient is another session."""
    to = str(tool_input.get("to", ""))
    if (to == "main" and event.get("agent_id")) or (not to.startswith("sdlc/") and to in own_subagents(event)):
        return
    gate = gates.current()["message"]
    if gate == "auto" and to.startswith(f"sdlc/{os.environ.get('SDLC_EPIC', '')}/"):
        return
    text = "sdlc fleet: confirm outbound message"
    if gate != "ask" or not gates.unattended(MODE[0]):
        return decide("ask", text)
    import notify  # it loads the bus and the state, which no other call needs; failing here refuses the call

    notify.gate_blocked("message", f"SendMessage to {to}")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": text + gates.next_step("message")}}))


def bash_decision(tool_input: dict, allowed: list[str], cwd: str) -> None:
    command = tool_input.get("command", "")
    if why := fleetenv.refusal(command, [code for code, _ in code_bodies(command, cwd)]):
        return decide("deny", why)
    if grants_trust(command, cwd):
        return decide("deny", "sdlc fleet: only the owner trusts folders; ask them to run fleet.py trust --run from their own shell")
    if any(writes_protected(code, folder) for code, folder in code_bodies(command, cwd)):
        return decide("deny", f"sdlc fleet: code writes a protected file (.claude settings, .claude.json or .git/); {PROTECTED_ROUTE}")
    if any(writes_record(code, folder) for code, folder in code_bodies(command, cwd)):
        return decide("deny", RECORDS_ROUTE)
    told = shellread.with_assigned(command)
    if takes_shared_stash(told, cwd):
        return decide("deny", "sdlc fleet: this repository is shared by several worktrees, and so is its stash: another agent's work could be "
                      "taken or lost. Apply your own entry by its id (git stash list --format='%H %gs'), or commit on your own branch")
    only = narrowed(command, cwd)
    try:
        found = [searched_refusal(told, allowed, cwd),
                 landing_refusal(told, allowed, cwd) if only is None else None]  # an exact shape names each file it writes
    except Unreadable as why:
        return decide("deny", f"sdlc fleet: {why}")
    refused = min(filter(None, found), key=lambda r: r[0] != "deny", default=None)
    if refused and refused[0] == "deny":
        return decide(*refused)
    written = (write_targets(told, cwd) if only is None else only) + ([cwd] if not inside(cwd, allowed, system_ok=True) and line_writes(told) else [])
    targets = [t for t in written if "$" in t or real_place(t)]
    if any(is_record(t) for t in targets if "$" not in t):
        return decide("deny", RECORDS_ROUTE)
    protected = next((t for t in targets if "$" not in t and PROTECTED.search(os.path.realpath(t))), None)
    if protected:
        return decide("deny", f"sdlc fleet: command writes a protected file (.claude/settings*.json or .git/): {protected}")
    plugin = next((t for t in targets if "$" not in t and os.path.realpath(t).startswith(PLUGIN)), None)
    if plugin:
        return decide("deny", f"sdlc fleet: write into the plugin denied: {plugin}")
    if refused:
        return decide(*refused)
    strays = [t for t in targets if not inside(t, allowed, system_ok=True)]
    if strays:
        return decide("ask", f"sdlc fleet: command writes or changes git state outside the workspace: {strays[0]}")
    shell_process_gate(targets)


def shell_process_gate(targets: list[str]) -> None:
    """Writes through the shell meet the same rule as edits: no source change before /sdlc:init and /sdlc:plan."""
    workspace = os.environ.get("SDLC_AGENT_WORKSPACE", "")
    edited = (t for t in targets if "$" not in t and not isinstance(t, OtherRepository))
    missing = next((m for t in edited for m in [process_gap(t, workspace)] if m), None)
    if missing:
        decide("deny", f"sdlc fleet: no source edits before {missing}, through the shell either; run it first")


def edit_decision(tool_input: dict, allowed: list[str], workspace: str) -> int:
    target = tool_input.get("file_path") or tool_input.get("notebook_path")
    if target and is_record(target):
        print(f"{RECORDS_ROUTE}: {target}", file=sys.stderr)
        return 2
    if target and (not inside(target, allowed) or PROTECTED.search(os.path.realpath(target))):
        print(f"sdlc fleet: write outside workspace {workspace} or to a protected file denied: {target}", file=sys.stderr)
        return 2
    if target and DEFINITIONS.search(os.path.realpath(target)):
        print(f"sdlc fleet: {target} is the check definition; agents do not edit it: a change goes through a PR a human merges", file=sys.stderr)
        return 2
    missing = process_gap(target or "", workspace)
    if missing:
        print(f"sdlc fleet: no source edits before {missing}; run it first (a change under about 20 lines still gets a one-slice plan)", file=sys.stderr)
        return 2
    return 0


def repo_of(path: str, home: str) -> str:
    """The folder whose .sdlc governs the path: the nearest one that has .sdlc (so a submodule or nested repo inside the
    clone is still governed by the clone), else the nearest git repository, else the workspace itself."""
    chain, here = [], path if os.path.isdir(path) else os.path.dirname(path)
    while here.startswith(home) and here != os.path.dirname(here):
        chain.append(here)
        here = os.path.dirname(here)
    chain.append(home)
    with_sdlc = next((d for d in chain if os.path.isdir(os.path.join(d, ".sdlc"))), None)
    return with_sdlc or next((d for d in chain if os.path.exists(os.path.join(d, ".git"))), home)


def process_gap(target: str, workspace: str) -> str | None:
    """An agent edits source only after /sdlc:init and /sdlc:plan; .sdlc/ itself and the orchestrator are exempt."""
    real, home = os.path.realpath(target), os.path.realpath(workspace)
    if os.environ.get("SDLC_AGENT_NAME") == "orchestrator" or not real.startswith(home + os.sep) or "/.sdlc/" in real + "/":
        return None
    if os.path.isdir(real):
        return None  # a folder is a git operation's repository (rebase, merge, checkout), not a source edit
    sdlc = os.path.join(repo_of(real, home), ".sdlc")  # the clone sits one level below the agent's workspace
    if not os.path.exists(os.path.join(sdlc, "stack.json")):
        return "/sdlc:init"
    return None if os.path.exists(os.path.join(sdlc, "plan.md")) else "/sdlc:plan"


def writable(workspace: str, event: dict) -> list[str]:
    """The workspace and the session scratchpad; for the orchestrator also resources/, which is its to write."""
    root = os.environ.get("SDLC_FLEET_ROOT")
    shared = os.path.join(root, "resources") if root and os.environ.get("SDLC_AGENT_NAME") == "orchestrator" else None
    job = os.environ.get("CLAUDE_JOB_DIR")  # the session's own temp folder
    return [os.path.realpath(p) + os.sep for p in (workspace, event.get("scratchpad_dir"), shared, job) if p]


def _main() -> int:
    workspace = os.environ.get("SDLC_AGENT_WORKSPACE")
    if not workspace:
        return 0
    event = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    MODE[0] = event.get("permission_mode")
    tool, tool_input, allowed = event.get("tool_name"), event.get("tool_input", {}), writable(workspace, event)
    if tool == "SendMessage":
        message_decision(tool_input, event)
    elif tool == "Bash":
        bash_decision(tool_input, allowed, event.get("cwd") or workspace)
    else:
        return edit_decision(tool_input, allowed, workspace)
    return 0


def main() -> int:
    try:
        return _main()
    except Exception as exc:  # a crash must block, not rely on the host's onFailure
        print(f"sdlc: isolation hook could not run ({exc})", file=sys.stderr)
        return 2


if __name__ == "__main__":
    import hooktime

    sys.exit(hooktime.timed("isolate", main))
