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
PROTECTED_NAME = re.compile(r"\.claude\.json|\.git/|\.sdlc/(?:state|fleet)\.json")  # named by code that writes: these, and Claude's settings below
SETTINGS_NAME = re.compile(r"settings(\.local)?\.json")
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


def own_temp(command: str) -> str | None:
    """The user's own temp folder, for a plain line: nothing on it can point TMPDIR elsewhere or build a path that climbs out."""
    value = os.environ.get("TMPDIR", "")
    real = os.path.realpath(value) + os.sep if value else ""
    return real if real.startswith(TEMP_ROOTS) and real not in TEMP_ROOTS and plain_line(command, globs=False) else None


def scratch(path: str, temp: str | None) -> bool:
    """A shell write inside the temp folder that neither lies in the fleet nor holds it."""
    if not temp or "$" in path:
        return False
    real = os.path.realpath(path) + os.sep
    fleet = (os.path.dirname(os.path.realpath(os.environ["SDLC_AGENT_WORKSPACE"])), os.environ.get("SDLC_FLEET_ROOT"))
    kept = [os.path.join(os.path.realpath(folder), "") for folder in fleet if folder]
    return real.startswith(temp) and real != temp and not any(real.startswith(folder) or folder.startswith(real) for folder in kept)


REDIRECT = re.compile(r"(?<![<&\d])(?:\d|&)?>>?\|?(?![>&=])\s*([^\s;&|<>()]+)")  # a file target; `2>&1` duplicates a stream and `>=` compares
VERB = re.compile(r"[\"']?(?:\S*/)?(tee|cp|mv|rm|rsync|install|ln|mkdir|touch|truncate|chmod|chown|sed[\"']?\s+-i|perl[\"']?\s+-p?i)\b")
WORD = re.compile(r"\"[^\"]*\"|'[^']*'|[^\s()]+")
DD_OUT = re.compile(r"\bdd\b.*?\bof=(\S+)")
GIT_WRITE = re.compile(r"[\"']?(?:\S*/)?git[\"']?\s+((?:(?:-C\s+\S+|--git-dir=\S+|--work-tree=\S+|-c\s+\S+)\s+)*)(merge|checkout|switch|reset|rebase|commit|apply|am|cherry-pick|push|branch|worktree)(?![\w-])([^;&|#\n`$()]*)")  # rest stops at the next command or comment
BRANCH_FLAGS = {"-a", "-r", "-v", "-vv", "--all", "--remotes", "--verbose"}  # list modifiers: read-only alone, but they do not force list mode
BRANCH_LISTS = {"-l", "--list", "--show-current", "--contains", "--no-contains", "--merged", "--no-merged"}  # these force list mode
BRANCH_WRITES = re.compile(r"^(-[a-zA-Z]*[dDmMcCfu]|--(delete|move|copy|force|set-upstream-to|unset-upstream|edit-description|track|no-track)\b)")
GIT_PLACE = re.compile(r"-C\s+(\S+)|--git-dir=(\S+)|--work-tree=(\S+)")


# what a write verb writes. Narrowed only on a plain line: simple commands from a short list, every word written as it reads.
# Any other line keeps every path judged, so a shape nobody thought of gets the answer it always got
SHELL_WORD = re.compile(r'''(?:"(?:\\.|[^"\\])*"|'[^']*'|\\.|[^\s"'\\()])+''', re.DOTALL)
NOISE = (re.compile(r"(?<!\S)#.*", re.DOTALL), re.compile(r"\d*>&(?:\d+|-)"),
         re.compile(r"(?<!<)\d*<(?![<(&>])\s*[^\s;&|<>()]+"), REDIRECT)  # a comment, a duplicated stream, what is only read, and redirects
TEMP_WORD = r"\$(?:TMPDIR\b|\{TMPDIR\})(?:/[\w./@+-]*)?"  # the one variable a plain word may hold
PLAIN = re.compile(rf'''(?:'[^']*'|"(?:[^"$`\\]|{TEMP_WORD})*"|{TEMP_WORD}|(?:~(?=/))?[\w./@%+=:,^#-]+)''')  # a word that reads as written
GLOB = re.compile(r"(?!.*(?:^|/)\.[^/]*[*?\[])[\w./@%+=:,^-]*/[\w./@%+=:,^*?\[\]-]*")  # under a folder, never matching hidden files
CONTROL = re.compile(r"\.claude|\.git(?![\w-])|\.sdlc|settings(?:\.local)?\.json|sdlc\.check\.json", re.IGNORECASE)  # copied by name into a folder
NARROWED = {"cp", "rsync", "install", "sed", "perl", "chmod", "chown", "tee", "mv", "rm", "mkdir", "touch", "truncate"}
HARMLESS = {"ls", "cat", "head", "tail", "grep", "wc", "echo", "pwd", "true"}  # none changes a variable, a folder or a file
LEADING_CD = re.compile(r"\s*cd\s+[^-\s]\S*\s*&&")
SAFE_OPTIONS = {  # options of a copy that take no value, write nothing else and leave every source as it is
    "cp": re.compile(r"-[afinprRvLPHXc]+|--"),
    "rsync": re.compile(r"-[avzrhnqculptgoDP]+|--(?:delete|verbose|archive|recursive|dry-run)?"),
    "install": re.compile(r"-[Ccpv]+|--"),
}
SED_FLAGS, PERL_FLAGS, MODE_FLAGS = re.compile(r"-(?:i(?:\.\w+)?|[Enrsz]+)"), re.compile(r"-(?:[pnlwi]+|i\.\w+|0\d*)"), re.compile(r"-[RvfhHLP]+")
SUBSTITUTE = r"(?:s|y)([/#|,:_!=+])(?:(?!\1)[^\\\n]|\\.)*\1(?:(?!\1)[^\\\n]|\\.)*\1"
SCRIPTS = {  # the only programs dropped from judging: ones that change text and can do nothing else
    "sed": re.compile(rf"(?:{SUBSTITUTE}[gIip0-9]*|(?:\d+|\$)(?:,(?:\d+|\$))?[dp]|/[^/\n]*/[dp])(?:;|$)"),
    "perl": re.compile(rf"{SUBSTITUTE}[gimsx0-9]*(?:;|$)"),
}
# a bracket hides a delimiter from sed; perl runs code held in a subscript or a block
SCRIPT_RISK = {"sed": re.compile(r"\["), "perl": re.compile(r"\[|@|\$(?![1-9](?![\[{\w-])|[/#|,:!=+]|$)|\(\?\??\{")}


def bare_words(segment: str, shown: str) -> list[str] | None:
    """The command's own words without comments, inputs and redirects; None when any other shell syntax is on the segment."""
    if re.search(r"\$\(|`|<<", shown) or "\\\n" in segment:
        return None
    for noise in NOISE:
        for found in list(noise.finditer(shown)):
            segment, shown = (t[:found.start()] + " " * len(found.group(0)) + t[found.end():] for t in (segment, shown))
    if re.search(r"[<>(){}]", shown.replace("${TMPDIR}", "")) or SHELL_WORD.sub("", segment).strip():
        return None
    return SHELL_WORD.findall(segment)


def command_name(word: str) -> str:
    return re.sub(r"^(?:/usr)?/bin/", "", word)


def plain_words(segment: str, shown: str, *, globs: bool) -> list[str] | None:
    words = bare_words(segment, shown)
    if words is None or not all(PLAIN.fullmatch(w) or globs and GLOB.fullmatch(w) for w in words):
        return None
    return words


def plain_line(command: str, *, globs: bool = True) -> bool:
    """Every command on the line is written plainly and is one of a short list; only one `cd <folder> &&` may lead. A copy
    that can recreate a link is alone, so nothing after it can write through one."""
    commands = [plain_words(segment, shown, globs=globs) for segment, shown in shellread.segments(command)]
    if any(words is None for words in commands):
        return False
    run = [words for words in commands if words]
    if run and run[0][0] == "cd":
        if len(run[0]) != 2 or not LEADING_CD.match(command):
            return False
        run = run[1:]
    if any(command_name(words[0]) not in NARROWED | HARMLESS for words in run):
        return False
    return len(run) == 1 or not any(links_kept(command_name(words[0]), words[1:]) for words in run)


def links_kept(name: str, args: list[str]) -> bool:
    return name == "rsync" or name == "cp" and any(re.fullmatch(r"-\w*[aRrP]\w*", shellread.unquoted(a)) for a in args)


def script_and_operands(command: str, args: list[str]) -> tuple[list[str], list[str]] | None:
    """(the script or mode, the files); None for a flag not known here."""
    flags, scripts, operands, rest = {"sed": SED_FLAGS, "perl": PERL_FLAGS}.get(command, MODE_FLAGS), [], [], iter(args)
    for word in rest:
        bare = shellread.unquoted(word)
        if (command == "sed" and bare == "-e") or (command == "perl" and re.fullmatch(r"-[pnlw]*e", bare)):
            scripts.append(shellread.unquoted(next(rest, "")))
        elif bare.startswith("-") and not flags.fullmatch(bare):
            return None
        elif bare and not bare.startswith("-"):  # sed -i '' has an empty backup suffix
            operands.append(word)
    if scripts or command == "perl":  # perl without -e runs its first operand as a program
        return (scripts, operands) if scripts else None
    return [shellread.unquoted(w) for w in operands[:1]], operands[1:]


def only_edits_text(command: str, script: str) -> bool:
    if command in SCRIPT_RISK and SCRIPT_RISK[command].search(script):
        return False
    return command not in SCRIPTS or bool(script) and not SCRIPTS[command].sub("", script)


def edited_files(command: str, args: list[str]) -> list[str] | None:
    """The files sed, perl, chmod or chown change; None unless the script or mode is one that can do nothing else."""
    read = script_and_operands(command, args)
    if not read or not read[1] or not all(only_edits_text(command, script) for script in read[0]):
        return None
    return read[1]


def may_bring_more(command: str, args: list[str], sources: list[str], target: str, cwd: str) -> bool:
    """The copy would make something its destination does not show: a link to a source, or files merged over a clone's own."""
    if not links_kept(command, args):
        return False
    if any(os.path.islink(resolve(shellread.unquoted(s), cwd).rstrip("/")) for s in sources):
        return True
    landed = os.path.join(os.path.realpath(resolve(shellread.unquoted(target), cwd)), "")
    holds_control = any(os.path.exists(os.path.join(landed, name)) for name in (".git", ".claude", ".sdlc"))
    return holds_control or os.path.join(os.path.realpath(cwd), "").startswith(landed)


def copy_destination(command: str, args: list[str], cwd: str) -> list[str] | None:
    """The last operand of cp, rsync or install. None for any other option, a remote host, and for ln: a link lets a later
    write reach its source."""
    safe = SAFE_OPTIONS.get(command)
    options = [w for w in map(shellread.unquoted, args) if w.startswith("-")]
    operands = [w for w in args if not shellread.unquoted(w).startswith("-")]
    if not safe or len(operands) < 2 or not all(safe.fullmatch(o) for o in options):
        return None
    remote = command == "rsync" and any(re.match(r"[^/]*:", shellread.unquoted(w)) for w in operands)
    recursive = command == "rsync" or any(re.search("[aRr]", o) for o in options)
    if remote or writes_through_link(operands[:-1], operands[-1], cwd, recursive=recursive):
        return None
    return None if may_bring_more(command, args, operands[:-1], operands[-1], cwd) else operands[-1:]


def holds_link(folder: str, limit: int = 2000) -> bool:
    """A link anywhere below the folder; a tree too large to look through counts as holding one."""
    seen = 0
    for base, folders, files in os.walk(folder):
        seen += len(folders) + len(files)
        if seen > limit or any(os.path.islink(os.path.join(base, name)) for name in folders + files):
            return True
    return False


def writes_through_link(sources: list[str], target: str, cwd: str, *, recursive: bool) -> bool:
    """A folder destination already holds a link the copy could write through, so the write lands wherever it points."""
    folder = resolve(shellread.unquoted(target), cwd)
    if not os.path.isdir(folder):
        return False
    if recursive:
        return holds_link(folder)
    names = [shellread.unquoted(s) for s in sources]
    if any(n.endswith(("/", "/.", "..")) or n == "." or re.search(r"[*?\[]", n) for n in names):  # which names arrive is not on the line
        return any(entry.is_symlink() for entry in os.scandir(folder))
    return any(os.path.islink(os.path.join(folder, os.path.basename(n))) for n in names)


def unsure_where(word: str, cwd: str) -> bool:
    """A destination whose text does not say where it lands: it climbs back out, passes through a link, or is a relative
    name outside the folder the command runs in."""
    name = shellread.unquoted(word)
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if ".." in parts[next((i for i, p in enumerate(parts) if p != ".."), len(parts)):]:
        return True
    if name.startswith(("/", "~", "$")):
        return False
    home = os.path.realpath(cwd)
    landed = os.path.realpath(os.path.join(cwd, name))
    return "$" in cwd or landed != os.path.normpath(os.path.join(home, name)) or not (landed + os.sep).startswith(home + os.sep)


def destinations(segment: str, shown: str, cwd: str) -> list[str] | None:
    """The words this write verb writes to, on a plain line. None: not read with certainty, so every path is judged."""
    words = bare_words(segment, shown)
    command = command_name(words[0]) if words else ""
    if words is None or command not in NARROWED:
        return None
    if command in ("tee", "mv", "rm", "mkdir", "touch", "truncate"):
        return words  # every word, and mv changes its source too
    args = words[1:]
    if any(CONTROL.search(w) or command not in ("cp", "rsync", "install") and not PLAIN.fullmatch(w) for w in args):
        return None
    if args and not PLAIN.fullmatch(args[-1]):
        return None
    found = edited_files(command, args) if command in ("sed", "perl", "chmod", "chown") else copy_destination(command, args, cwd)
    return None if found is None or any(unsure_where(w, cwd) for w in found) else found


def verb_paths(segment: str, shown: str, cwd: str, *, plain: bool) -> list[str]:
    words = destinations(segment, shown, cwd) if plain else None
    if words is None:
        return segment_paths(REDIRECT.sub(" ", segment), cwd)
    return [path for word in words for path in segment_paths(word, cwd)]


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


def command_targets(segment: str, shown: str, cwd: str, *, plain: bool) -> list[str]:
    """What one simple command writes: redirect files, every path given to a write verb, dd's output, a git write's repository,
    what the code handed to a shell writes, and the paths of interpreter code that shows a write."""
    at = shellread.AT_COMMAND.match(shown).end()
    targets = redirect_targets(segment, shown, cwd) + git_targets(segment, GIT_WRITE.match(shown, at), cwd)
    targets += [resolve(segment[m.start(1):m.end(1)], cwd) for m in DD_OUT.finditer(shown)]
    if VERB.match(shown, at):
        targets += verb_paths(segment, shown, cwd, plain=plain)
    elif shellread.SHELL_CODE.match(shown, at):
        code = shellread.SHELL_CODE.match(shown, at).end()
        for inner in shellread.quoted_words(segment[code:]) or [segment[code:]]:
            targets += write_targets(inner, cwd, narrow=False)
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


# the one macOS form whose empty backup suffix is skipped: a plain script, then files named absolutely, and nothing else
MAC_SED = re.compile(r"""\s*sed\s+-i\s+(?:''|"")\s+(?:-e\s+)?(?:'[^']*'|(?!-)[\w./#|,:=+]+)(?:\s+[/~][\w./@%+=:,-]*)+\s*""")


def written_names(segment: str, shown: str) -> list[str]:
    """The words a redirect or write verb writes to: a copy writes its last word, and sed, perl, chmod and chown take a script or mode first."""
    names = [segment[m.start(1):m.end(1)] for m in REDIRECT.finditer(shown)]
    verb = VERB.match(shown, shellread.AT_COMMAND.match(shown).end())
    if not verb:
        return names
    words = [w for w in WORD.findall(REDIRECT.sub(" ", segment[verb.end():])) if not w.startswith("-")]
    command = verb.group(1).split()[0].strip("\"'")
    if MAC_SED.fullmatch(segment):
        words = words[1:]  # the empty backup suffix of macOS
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


def write_targets(command: str, cwd: str, *, narrow: bool = True) -> list[str]:
    """Every path the command writes, simple command by simple command, following `cd` so relative targets resolve where they land."""
    line, codes = shellread.without_heredocs(command)
    targets = [t for inner in shellread.substitutions(line) for t in write_targets(inner, cwd, narrow=False)]
    for _, body in codes:
        written = segment_paths(body, cwd) if shellread.WRITE_SIGN.search(body) else []
        targets += [p for p in written if p.strip("/") or re.search(r"""["']//+["']""", body)]  # bare // is a comment there
    plain = narrow and plain_line(command)
    for segment, shown, here in walk(line, cwd):
        targets += command_targets(segment, shown, here, plain=plain)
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
    claude_settings = SETTINGS_NAME.search(code) and ".claude" in code + cwd
    return bool(shellread.WRITE_SIGN.search(code) and (PROTECTED_NAME.search(code) or claude_settings))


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


def outside(targets: list[str], allowed: list[str], command: str) -> list[str]:
    """The targets neither the workspace, a system folder nor the user's temp folder covers."""
    temp = own_temp(command)
    return [t for t in targets if not inside(t, allowed, system_ok=True) and not scratch(t, temp)]


def bash_decision(tool_input: dict, allowed: list[str], cwd: str) -> None:
    command = tool_input.get("command", "")
    if overrides_fleet(command):
        return decide("deny", "sdlc fleet: command sets or unsets an SDLC_* variable; run it without the prefix")
    if grants_trust(command, cwd):
        return decide("deny", "sdlc fleet: only the owner trusts folders; ask them to run fleet.py trust --run from their own shell")
    if any(writes_protected(code, folder) for code, folder in code_bodies(command, cwd)):
        return decide("deny", f"sdlc fleet: code writes a protected file (.claude settings, .claude.json or .git/); {PROTECTED_ROUTE}")
    written = write_targets(command, cwd) + ([cwd] if not inside(cwd, allowed, system_ok=True) and line_writes(command) else [])
    targets = [t for t in written if "$" in t or real_place(t)]
    protected = next((t for t in targets if "$" not in t and PROTECTED.search(os.path.realpath(t))), None)
    if protected:
        return decide("deny", f"sdlc fleet: command writes a protected file (.claude/settings*.json or .git/): {protected}")
    plugin = next((t for t in targets if "$" not in t and os.path.realpath(t).startswith(PLUGIN)), None)
    if plugin:
        return decide("deny", f"sdlc fleet: write into the plugin denied: {plugin}")
    strays = outside(targets, allowed, command)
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
