#!/usr/bin/env python3
"""PreToolUse in a fleet agent (SDLC_AGENT_WORKSPACE set): deny edits outside the workspace, ask before any outbound message,
ask before a Bash command that writes or runs git state changes against a path outside the workspace. Inert otherwise."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import gates
import notify
import shellread

PLUGIN = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)) + os.sep
SYSTEM = ("/usr/", "/bin/", "/sbin/", "/opt/", "/dev/", "/tmp/", "/private/tmp/", PLUGIN)  # Bash may name these; file tools never
TEMP_ROOTS = ("/var/folders/", "/private/var/folders/")  # where the user's own $TMPDIR lies on macOS
PATHS = re.compile(r"(?<![\w.-])(/[\w./@+-]+)(?![\w:])")  # not a /slash:command, not mid-word
RELATIVE = re.compile(r"(?<![\w/.$-])((?:~|\.\.?|\$\{?\w+\}?)(?:/[\w.@+$-]+)*/?)(?![\w:])")
OVERRIDES = re.compile(r"(^|[\s;&|(])((env\s+(-\S+\s+)*)?SDLC_[A-Z_]+=|(export|unset)\s+SDLC_[A-Z_]+)")  # identity and gates come from the launcher, never the command line
PROTECTED = re.compile(r"/(\.claude/settings(\.local)?\.json|\.git(/|$)|\.sdlc/(state|fleet)\.json$)")  # these files carry the isolation itself and the check and review records


DEFINITIONS = re.compile(r"/(sdlc\.check\.json|\.sdlc/stack\.json)$")  # what "green" means is not the agent's to change
PROTECTED_NAME = re.compile(r"\.claude\.json|\.git/|\.sdlc/(?:state|fleet)\.json", re.IGNORECASE)  # named by code that writes: these, and Claude's settings below
SETTINGS_NAME = re.compile(r"settings(\.local)?\.json", re.IGNORECASE)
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
DD_OUT = re.compile(r"\bdd\b.*?\bof=(\S+)")
GIT_WRITE = re.compile(r"[\"']?(?:\S*/)?git[\"']?\s+((?:(?:-C\s+\S+|--git-dir=\S+|--work-tree=\S+|-c\s+\S+)\s+)*)(merge|checkout|switch|reset|rebase|commit|apply|am|cherry-pick|push|branch|worktree)(?![\w-])([^;&|#\n`$()]*)")  # rest stops at the next command or comment
BRANCH_FLAGS = {"-a", "-r", "-v", "-vv", "--all", "--remotes", "--verbose"}  # list modifiers: read-only alone, but they do not force list mode
BRANCH_LISTS = {"-l", "--list", "--show-current", "--contains", "--no-contains", "--merged", "--no-merged"}  # these force list mode
BRANCH_WRITES = re.compile(r"^(-[a-zA-Z]*[dDmMcCfu]|--(delete|move|copy|force|set-upstream-to|unset-upstream|edit-description|track|no-track)\b)")
GIT_PLACE = re.compile(r"-C\s+(\S+)|--git-dir=(\S+)|--work-tree=(\S+)")


def git_read_only(verb: str, rest: str) -> bool:
    """git branch only lists when it names no branch or asks for a list, and carries no flag that changes a branch;
    git worktree list only reads. Anything else stays a write: fail closed."""
    words = rest.split()
    if verb == "worktree":
        return words[:1] == ["list"]
    if verb != "branch" or any(BRANCH_WRITES.match(w) for w in words):
        return False
    flags = [w.split("=", 1)[0] for w in words if w.startswith("-")]
    if any(f not in BRANCH_FLAGS | BRANCH_LISTS for f in flags):
        return False  # an option that takes a value (--format, --sort) could hide a branch name: judge it a write
    return len(flags) == len(words) or any(f in BRANCH_LISTS for f in flags)


def resolve(token: str, cwd: str) -> str:
    token = os.path.expandvars(os.path.expanduser(token.strip("'\"")))
    return token if token.startswith("/") or "$" in token else os.path.join(cwd, token)


def segment_paths(segment: str, cwd: str) -> list[str]:
    found = list(PATHS.findall(segment)) + [resolve(t, cwd) for t in RELATIVE.findall(segment)]
    return [p if p.startswith("/") or "$" in p else os.path.join(cwd, p) for p in found]


def redirect_targets(segment: str, shown: str, cwd: str) -> list[str]:
    return [resolve(segment[m.start(1):m.end(1)], cwd) for m in REDIRECT.finditer(shown)]


def git_targets(segment: str, git: re.Match | None, cwd: str) -> list[str]:
    """The repository a git write at command position changes; `git` matched the masked segment, so its words are read back from the original."""
    if not git or git_read_only(git.group(2), segment[git.start(3):git.end(3)]):
        return []
    places = [next(p for p in m if p) for m in GIT_PLACE.findall(segment[git.start(1):git.end(1)])]
    return [resolve(p, cwd) for p in places] or [cwd]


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


def walk(line: str, cwd: str):
    """(segment, masked segment, folder it runs in) for every simple command but cd; a cd inside ( ) ends with its subshell."""
    outer: list[str] = []
    for segment, shown in shellread.segments(line):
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


def segment_targets(text: str, cwd: str) -> list[str]:
    return write_targets(text, cwd)


def shell_strings(segment: str, shown: str) -> list[str]:
    """The command strings this simple command hands to another shell."""
    shell = shellread.SHELL_CODE.match(shown, shellread.AT_COMMAND.match(shown).end())
    return shellread.quoted_words(segment[shell.end():]) if shell else []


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


def overrides_fleet(command: str) -> bool:
    """The line sets or unsets an SDLC_* variable as a command, itself or in code it hands to a shell; text that only mentions one does not."""
    line, _ = shellread.without_heredocs(command)
    if OVERRIDES.search(shellread.mask(line)):
        return True
    nested = list(shellread.substitutions(line))
    for segment, shown in shellread.segments(line):
        code = shellread.SHELL_CODE.match(shown, shellread.AT_COMMAND.match(shown).end())
        nested += shellread.quoted_words(segment[code.end():]) if code else []
    return any(overrides_fleet(inner) for inner in nested)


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
    notify.gate_blocked("message", f"SendMessage to {to}")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": text + gates.next_step("message")}}))


def bash_decision(tool_input: dict, allowed: list[str], cwd: str) -> None:
    command = tool_input.get("command", "")
    if overrides_fleet(command):
        return decide("deny", "sdlc fleet: command sets or unsets an SDLC_* variable; run it without the prefix")
    if grants_trust(command, cwd):
        return decide("deny", "sdlc fleet: only the owner trusts folders; ask them to run fleet.py trust --run from their own shell")
    if any(writes_protected(code, folder) for code, folder in code_bodies(command, cwd)):
        return decide("deny", f"sdlc fleet: code writes a protected file (.claude settings, .claude.json or .git/); {PROTECTED_ROUTE}")
    only = narrowed(command, cwd)
    written = (write_targets(command, cwd) if only is None else only) + ([cwd] if not inside(cwd, allowed, system_ok=True) and line_writes(command) else [])
    targets = [t for t in written if "$" in t or real_place(t)]
    protected = next((t for t in targets if "$" not in t and PROTECTED.search(os.path.realpath(t))), None)
    if protected:
        return decide("deny", f"sdlc fleet: command writes a protected file (.claude/settings*.json or .git/): {protected}")
    plugin = next((t for t in targets if "$" not in t and os.path.realpath(t).startswith(PLUGIN)), None)
    if plugin:
        return decide("deny", f"sdlc fleet: write into the plugin denied: {plugin}")
    strays = [t for t in targets if not inside(t, allowed, system_ok=True)]
    if strays:
        return decide("ask", f"sdlc fleet: command writes or changes git state outside the workspace: {strays[0]}")
    shell_process_gate(targets)


def shell_process_gate(targets: list[str]) -> None:
    """Writes through the shell meet the same rule as edits: no source change before /sdlc:init and /sdlc:plan."""
    workspace = os.environ.get("SDLC_AGENT_WORKSPACE", "")
    missing = next((m for t in targets if "$" not in t for m in [process_gap(t, workspace)] if m), None)
    if missing:
        decide("deny", f"sdlc fleet: no source edits before {missing}, through the shell either; run it first")


def edit_decision(tool_input: dict, allowed: list[str], workspace: str) -> int:
    target = tool_input.get("file_path") or tool_input.get("notebook_path")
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
