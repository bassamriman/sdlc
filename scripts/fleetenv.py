"""The fleet's variables, and the commands that may not run without them: git, gh, claude and this plugin's scripts. A hook
runs inside the session, so its own variables are right; a command it judges must not clear or replace them. Python 3.9+."""
from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

import shellread

SCRIPTS = Path(__file__).resolve().parent
PLUGIN_SCRIPTS = frozenset(p.name for p in SCRIPTS.glob("*.py"))
PROGRAMS = frozenset({"git", "gh", "claude"})
MARKERS = frozenset({"CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CONFIG_DIR"})  # besides SDLC_*: how a session's commands are known
ASSIGNED = re.compile(r"(^|[\s;&|(])((env\s+(-\S+\s+)*)?SDLC_[A-Z_]+=|(export|unset)\s+SDLC_[A-Z_]+)")
REDIRECT = re.compile(r"\d*>>?\s*(?:&\d*|[^\s;|&]*)|<+\s*[^\s<>;|&]*")
DECLARES = frozenset({"export", "unset", "declare", "typeset", "readonly", "local", "read", "for", "getopts", "mapfile"})
WRAPPERS = frozenset({"nohup", "command", "time", "nice", "ionice", "stdbuf", "timeout", "setsid", "caffeinate", "xargs", "exec",
                      "sudo", "env", "!", "then", "do", "if", "else", "elif", "while", "until", "xcrun", "arch", "flock"})
TAKES_VALUE = {"env": {"-u", "-C", "-P", "--unset", "--chdir"}, "nice": {"-n"}, "exec": {"-a"}, "sudo": {"-u", "-g", "-C"},
               "xargs": {"-n", "-I", "-P", "-L"}, "timeout": {"-s", "-k"}, "stdbuf": set(), "ionice": {"-c", "-n"}}
SPAWNS = frozenset({"find", "xargs", "parallel", "make"})  # they hand their environment to what they start
NAME = re.compile(r"[\w*$?{}!\[\]]+")  # a variable, a pattern of names or an expansion; not a prompt or a value
ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)\+?=(.*)", re.DOTALL)
CODE_CLEARS = re.compile(
    r"(?:environ(?:\.pop\(|\.setdefault\(|\[)|unsetenv\(|putenv\(|delete\s+process\.env[.\[]|ENV\.delete\()\s*[\"']?"
    r"(?:SDLC_|CLAUDECODE|CLAUDE_CODE_SESSION|CLAUDE_CONFIG_DIR)|environ\.clear\(|\benv\s*=\s*\{\s*\}")
CODE_RUNS = re.compile(r"\b(?:subprocess|os\.system|os\.exec\w*|os\.spawn\w*|popen|child_process|exec(?:Sync|File)?|system)\b")
CODE_NAMES = re.compile(r"\b(?:git|gh|claude)\b|\b(?:fleet|bus|state|check)\.py\b|\b(?:import|from)\s+(?:fleet|bus|gates|state|caller)\b")

REFUSAL = ("sdlc fleet: this clears or replaces the fleet's variables for a command that runs git, gh, claude or a script of the "
           "plugin. Run it as it is. Reading them is fine, and a test run may drop them: env -u SDLC_FLEET_ROOT python3 -m unittest ...")


def fleets(name: str) -> bool:
    """A variable of the fleet's, or one that cannot be read on the line."""
    return name.startswith("SDLC_") or name in MARKERS or "$" in name or "*" in name


def env_clears(option: str, value: str) -> bool:
    if option in ("-", "-i", "--ignore-environment"):
        return True
    if option.startswith("--unset="):
        return fleets(option.split("=", 1)[1])
    if option in ("-u", "--unset"):
        return fleets(value)
    if option.startswith("-") and not option.startswith("--"):  # a cluster, as in -iu NAME or -uNAME
        letters, _, name = option[1:].partition("u")
        return "i" in letters or ("u" in option[1:] and fleets(name or value))
    return False


class Command:
    """One simple command: whether it drops the fleet's variables, and the words from the program on."""

    def __init__(self, words: list[str]) -> None:
        self.cleared, self.words = False, list(words)
        self.strip()

    def strip(self) -> None:
        while self.words:
            word, assigned = self.words[0].lstrip("({"), ASSIGNMENT.fullmatch(self.words[0].lstrip("({"))
            if not word or word.endswith("()"):  # a group or a function opens: the command is what follows
                self.words.pop(0)
                continue
            self.words[0] = word
            if assigned:
                self.cleared |= fleets(assigned[1])
                self.words.pop(0)
            elif os.path.basename(word) in WRAPPERS:
                self.options(os.path.basename(self.words.pop(0)))
            else:
                return

    def options(self, wrapper: str) -> None:
        kept = wrapper != "sudo"
        while self.words and (self.words[0].startswith("-") or wrapper == "timeout" and self.words[0][:1].isdigit()):
            option = self.words.pop(0)
            value = self.words[0] if self.words else ""
            if wrapper == "env":
                self.cleared |= env_clears(option, value)
                if option in ("-S", "--split-string"):
                    self.words[:1] = value.split()
                    continue
            kept |= wrapper == "sudo" and (option == "-E" or option.startswith("--preserve-env"))
            self.cleared |= wrapper == "exec" and "c" in option[1:]
            if option in TAKES_VALUE.get(wrapper, ()) and self.words:
                self.words.pop(0)
        self.cleared |= not kept


def plugin_script(word: str) -> bool:
    path = Path(os.path.expandvars(word))
    return path.name in PLUGIN_SCRIPTS and (path.parent.name == "scripts" or "$" in word)


def guarded(words: list[str]) -> bool:
    """The command runs git, gh, claude or a script of the plugin."""
    if not words:
        return False
    program = os.path.basename(words[0])
    if program in PROGRAMS or plugin_script(words[0]):
        return True
    if program in SPAWNS:
        return any(os.path.basename(w) in PROGRAMS or plugin_script(w) for w in words[1:])
    if re.fullmatch(r"python[0-9.]*|(?:ba|z|da)?sh|node", program):
        script = next((w for w in words[1:] if not w.startswith("-")), "")
        return plugin_script(script)
    return False


def words_of(segment: str) -> list[str]:
    """The words of one simple command, redirects and comments left out."""
    segment = shellread.without_comments(segment)
    for found in reversed(list(REDIRECT.finditer(shellread.mask(segment)))):
        segment = segment[:found.start()] + " " + segment[found.end():]
    try:
        return shlex.split(segment.rstrip(" )}"))
    except ValueError:
        return segment.split()


def names_a_variable(words: list[str]) -> bool:
    """`unset`, `export -n`, `read` and their like, naming a fleet variable; `declare -p` and `export -p` only read."""
    if not words or words[0] not in DECLARES | {"printf"}:
        return False
    verb, rest = words[0], words[1:]
    if verb == "printf":
        rest = rest[1:2] if rest[:1] == ["-v"] else []
    if verb in ("declare", "typeset", "export", "readonly") and "-p" in rest:
        return False
    if verb == "for":
        rest = rest[:1]
    if verb == "read":  # the value of an option is no name it reads into
        rest = [w for i, w in enumerate(rest) if not (i and re.fullmatch(r"-[a-zA-Z]*[pdnNtuik]", rest[i - 1]))]
    names = (w.split("=", 1)[0].lstrip("+") for w in rest if not w.startswith("-"))
    return any(fleets(name) for name in names if NAME.fullmatch(name))


def shell_strings(segment: str, shown: str) -> list[str]:
    """The command strings this simple command hands to another shell."""
    shell = shellread.SHELL_CODE.match(shown, shellread.AT_COMMAND.match(shown).end())
    return shellread.quoted_words(segment[shell.end():]) if shell else []


def commands(line: str) -> list[tuple[Command, list[str]]]:
    """(simple command, what it hands to another shell) for every command of the line, substituted ones too."""
    text, _ = shellread.without_heredocs(line)
    found = [c for inner in shellread.substitutions(text) for c in commands(inner)]
    for segment, shown in shellread.segments(text, shellread.SIMPLE_END):  # find's -exec stays with its find
        found.append((Command(words_of(segment)), shell_strings(segment, shown)))
    return found


def runs_guarded(found: list[tuple[Command, list[str]]]) -> bool:
    return any(guarded(c.words) or any(runs_guarded(commands(inner)) for inner in handed) for c, handed in found)


def drops(line: str) -> bool:
    """Some command of the line that must have the fleet's variables would run without them."""
    found = commands(line)
    for command, handed in found:
        if command.cleared and runs_guarded([(command, handed)]):
            return True
        if names_a_variable(command.words) and (any("SDLC_" in w for w in command.words[1:]) or runs_guarded(found)):
            return True
        if any(drops(inner) for inner in handed):
            return True
    return False


def assigns(command: str) -> bool:
    """The line sets or unsets an SDLC_* variable as a command, itself or in code it hands to a shell; text that only mentions one does not."""
    line, _ = shellread.without_heredocs(command)
    if ASSIGNED.search(shellread.mask(line)):
        return True
    nested = list(shellread.substitutions(line))
    for segment, shown in shellread.segments(line):
        nested += shell_strings(segment, shown)
    return any(assigns(inner) for inner in nested)


def code_drops(code: str) -> bool:
    return bool(CODE_CLEARS.search(code) and CODE_RUNS.search(code) and CODE_NAMES.search(code))


def refusal(command: str, codes: list[str]) -> str | None:
    """Why this command line may not run in a fleet session; `codes` is the interpreter code it runs."""
    return REFUSAL if assigns(command) or drops(command) or any(map(code_drops, codes)) else None
