#!/usr/bin/env python3
"""Reads a shell command line the way the shell would: which text is a command and which is only data.

mask() hides quoted text and comments behind filler of the same length, so operators and command names are matched only where
the shell would act on them, while paths are still read from the original text at the same offsets."""
from __future__ import annotations

import re

HEREDOC = re.compile(r"(?<!<)<<(?!<)-?\s*(['\"]?)(\w+)\1")
QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
INTERPRETER = r"(?:\S*/)?(?:python[0-9.]*|node|perl|ruby)(?![\w.-])"
DATA_SINK = re.compile(r"^(?:\w+=\S*\s+)*(?:cat|tee|echo|printf)\b|\s(?:-F|--file|--body-file)\s*-(?:\s|$)")  # a heredoc fed to these is text
CODE_SINK = re.compile(rf"^(?:\w+=\S*\s+)*(?:sudo\s+|env\s+|uv\s+run\s+)?{INTERPRETER}")  # fed to these it is code in another language
SUBSTITUTION = re.compile(r"\$\([^)]*\)|`[^`]*`")
SHELL_SYNTAX = re.compile(r"[\s<>;&|()#`]")  # quoted text without any of these cannot pose as syntax, so it stays readable

WRAPPERS = r"then|do|else|elif|if|while|until|sudo|exec|command|env|time|nohup|xargs|nice|ionice|stdbuf|timeout|setsid|xcrun|caffeinate|flock|arch|!"
OPENERS = r"[({]\s*|\w+\s*\(\)\s*\{\s*|case\s+\S+\s+in\s+|[^\s()\"']*\)\s*"  # subshell, group, function body, case arm"
AT_COMMAND = re.compile(  # where the command name starts
    rf"\s*(?:(?:{OPENERS}))*(?:(?:(?:\S*/)?(?:{WRAPPERS})(?![\w/.-])(?:\s+(?:-[ugkns]\s+\S+|-\S+|\d\S*|/\S+(?=\s+\S*git\b)))*|\w+=\S*)\s+)*")
SEPARATOR = re.compile(r"&&|\|\||;|(?<!>)\||\n|(?<![<>&\\])&(?![>&])|\s-exec(?:dir)?\s")
SIMPLE_END = re.compile(r"&&|\|\||;|(?<!>)\||\n|(?<![<>&\\])&(?![>&])")  # like SEPARATOR, but find's -exec stays in its command
SHELL_CODE = re.compile(  # what follows is run by another shell
    r"[\"']?(?:\S*/)?(?:(?:ba|z|da)?sh[\"']?(?:\s+(?:-[oO]\s+\w+|-[\w-]+))*?\s+-\w*c\b|eval\b|ssh\b|(?:su|script)\b[^\n]*?\s-\w*c\b"
    r"|watch\b(?:\s+(?:-n\s+\S+|-\S+))*)")
INLINE_CODE = re.compile(rf"[\"']?{INTERPRETER}[\"']?(?:\s+-[\w-]+)*?\s+-[ceE]\b")
WRITE_SIGN = re.compile(
    r"open\([^)]*[,=]\s*[\"'][rbt]*(?:[wax]|\+)|open\([^,]+,\s*[\"'](?:>|\+<)|\.write(?!\w*\.)\w*\(|\bdump\(|\bopen\([^)]*O_(?:WRONLY|CREAT)"
    r"|\bos\.(?:remove|unlink|rename|replace|mkdir|makedirs|rmdir|chmod|chown|symlink|link|truncate|system|popen)|\bshutil\.|\bsubprocess\b"
    r"|\.(?:unlink|rmdir|rmtree|mkdir|touch|rename|chmod|symlink_to)\(|\b(?:writeFile|appendFile|unlink|rm|rmdir|mkdir|rename|copyFile|cp)(?:Sync)?\(|child_process|exec(?:Sync)?\("
    r"|\bFile\.(?:write|delete|open)|\bFileUtils\b|\bsystem\b"
    r"|\b(?:unlink|rename|rmdir|mkdir|truncate|symlink|chmod|chown|utime)(?:Sync)?\b\s*[(\"'$@]|createWriteStream|\bopenSync\([^)]*,"
    r"|\bFile\.new\b|\bsqlite3\b|\.open\(\s*[\"'][rbt]*[wax]"
    r"|(?<![-=<>])>>?\s*[\"']?/(?!/)")  # a shell redirect to an absolute path, inside the code


def unquoted(text: str) -> str:
    return text[1:-1] if len(text) > 1 and text[0] in "'\"" and text[-1] == text[0] else text


MOVE_CALL = re.compile(r"\.\s*(?:replace|rename)\s*\(")
UNBOUND_MOVE = re.compile(r"\bPath\s*\.\s*(?:replace|rename)\b")


def call_arguments(code: str, start: int) -> list[str]:
    """The arguments of the call whose opening parenthesis is at `start`, split at its own commas."""
    end, depth, parts, at = closing_paren(code, start), 0, [""], start + 1
    while at < end:
        quoted = quote_end(code, at) if code[at] in "'\"" else -1
        if code[at] == "\\":
            quoted = at + 1
        step = quoted - at + 1 if quoted >= at else 1
        depth += {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}.get(code[at], 0)
        if code[at] == "," and not depth:
            parts.append("")
        else:
            parts[-1] += code[at:at + step]
        at += step
    return [p.strip() for p in parts if p.strip()]


def moves_file(code: str) -> bool:
    """A replace or rename with one argument moves a file: pathlib's. A string's replace takes two, and a table's rename names a keyword."""
    for found in MOVE_CALL.finditer(code):
        arguments = call_arguments(code, found.end() - 1)
        if len(arguments) == 1 and not re.match(r"(?!target\b)\w+\s*=(?!=)", arguments[0]):
            return True
    return bool(UNBOUND_MOVE.search(code))


def double_end(text: str, start: int) -> int:
    """Index of the quote closing the double quote at `start`, past any $(...) with quoting of its own; -1 when it never closes."""
    at = start + 1
    while at < len(text):
        if text[at] == "\\":
            at += 2
            continue
        if text[at] == '"':
            return at
        if text.startswith("$(", at):
            at = closing_paren(text, at + 1)
        at += 1
    return -1


def quote_end(command: str, at: int) -> int:
    """Index of the quote closing the one at `at`; -1 when this is no quote or it never closes."""
    if command[at] == "'":
        return command.find("'", at + 1)
    return double_end(command, at) if command[at] == '"' else -1


def closing_paren(text: str, start: int) -> int:
    """Index of the parenthesis closing the one at `start`; quoted and escaped parentheses do not count."""
    depth, at = 0, start
    while at < len(text):
        char = text[at]
        if char == "\\":
            at += 2
            continue
        if char == "'" or char == '"':
            end = quote_end(text, at)
            at = len(text) if end < 0 else end + 1
            continue
        depth += {"(": 1, ")": -1}.get(char, 0)
        if depth == 0:
            return at
        at += 1
    return len(text) - 1


def mask_double(body: str) -> str:
    """A double-quoted body is data except for its $(...) and backticks, which the shell still runs."""
    out, at = list("_" * len(body)), 0
    while at < len(body):
        if body[at] == "\\":
            at += 2
            continue
        if body.startswith("$(", at) or body[at] == "`":
            end = closing_paren(body, at + 1) if body[at] == "$" else body.find("`", at + 1)
            end = len(body) - 1 if end < 0 else end
            out[at:end + 1] = body[at:end + 1]
            at = end
        at += 1
    return "".join(out)


def mask_span(span: str) -> str:
    if not SHELL_SYNTAX.search(span[1:-1]):
        return span
    body = "_" * (len(span) - 2) if span[0] == "'" else mask_double(span[1:-1])
    return span[0] + body + span[-1]


def hidden_at(command: str, at: int) -> tuple[int, str]:
    """(end, shown) for what starts at this position: an escape, a comment, a quoted span, or one plain character."""
    char = command[at]
    if char == "\\":
        return at + 2, "__"[:len(command[at:at + 2])]
    if char == "#" and (at == 0 or command[at - 1] in " \t\n;&|("):
        end = command.find("\n", at)
        end = len(command) if end < 0 else end
        return end, "#" * (end - at)
    end = quote_end(command, at)
    return (end + 1, mask_span(command[at:end + 1])) if end > at else (at + 1, char)


def mask(command: str) -> str:
    """The command with quoted text and comments replaced, character for character. An unclosed quote is left as it is: fail closed."""
    out, at = [], 0
    while at < len(command):
        at, shown = hidden_at(command, at)
        out.append(shown)
    return "".join(out)


COMMENT = re.compile(r"(?<![^ \t\n;&|(])#[^\n]*")


def without_comments(command: str) -> str:
    """The command less its comments: a `#` inside a word starts none."""
    out, kept = [], 0
    for found in COMMENT.finditer(mask(command)):
        out.append(command[kept:found.start()])
        kept = found.end()
    return "".join(out) + command[kept:]


ASSIGNED = re.compile(  # a plain value, or one under the session's job folder, alone as its own command
    r"""(?:^|[;\n])[ \t]*(?:export[ \t]+)?(?P<name>[A-Za-z_]\w*)=(?P<quote>["']?)"""
    r"""(?P<value>(?:\$\{?CLAUDE_JOB_DIR\}?(?!\w))?[\w./@%+=:,~-]*)(?P=quote)(?=[ \t]*(?:;|\n|&&|$))""")
NOT_STRAIGHT = re.compile(r"(?<![\w$./-])(?:if|for|while|until|case|select|function|eval|source|trap)(?![\w./-])|\(\s*\)|<<")
ASSIGNERS = r"(?<![\w-])(?:read|unset|declare|typeset|local|readonly|getopts|mapfile|printf[ \t]+-v)(?![\w-])[^;&|\n]*(?<![\w$])"


def surely_assigned(command: str, masked: str, found: re.Match) -> bool:
    """The assignment runs, outside every group and condition, and nothing else on the line sets the name."""
    before, name = masked[:found.start()].rstrip(" \t\n"), found["name"]
    if before.endswith(("&&", "||", "|")) or before.count("(") != before.count(")") or before.count("{") != before.count("}"):
        return False
    if found["quote"] == "'" and "$" in found["value"] or not found["value"]:
        return False
    return len(re.findall(rf"(?<![\w$]){name}\+?=", command)) == 1 and not re.search(ASSIGNERS + name + r"(?!\w)", command)


def filled(text: str, name: str, value: str) -> str:
    """`$name` and `${name}` replaced where the shell expands them: not in single quotes, a comment or after a backslash."""
    use = re.compile(rf"\$(?:\{{{name}\}}|{name}(?![\w\[]|:[A-Za-z]))")
    out, at = [], 0
    while at < len(text):
        found = use.match(text, at)
        if found:
            out.append(value)
            at = found.end()
            continue
        end = hidden_at(text, at)[0]
        span = text[at:end]
        out.append(use.sub(lambda _: value, span) if span.startswith('"') else span)
        at = end
    return "".join(out)


SHELL_SETS = {"PWD", "OLDPWD", "REPLY", "RANDOM", "SECONDS", "LINENO", "OPTARG", "OPTIND", "_"}  # the shell changes these itself


def with_assigned(command: str) -> str:
    """The command with each name it surely assigns once read as that value; every other name stays as written."""
    masked = mask(command)
    if NOT_STRAIGHT.search(masked) or len(ASSIGNED.findall(masked)) > 50:  # each one costs a pass over the line
        return command
    told, at, room = command, 0, 2 * len(command) + 4096
    while found := ASSIGNED.search(masked, at):
        at, name = found.end(), found["name"]
        if name in SHELL_SETS or f"${name}" not in told[at:] and f"${{{name}}}" not in told[at:]:
            continue
        if surely_assigned(told, masked, found):
            told = told[:at] + filled(told[at:], name, told[found.start("value") : found.end("value")])
            if len(told) > room:  # values built from each other double at every step
                return command
            masked = mask(told)
    return told


def segments(command: str, separators: re.Pattern = SEPARATOR) -> list[tuple[str, str]]:
    """(original, masked) for every simple command in the line."""
    masked, start, found = mask(command), 0, []
    for separator in separators.finditer(masked):
        found.append((command[start:separator.start()], masked[start:separator.start()]))
        start = separator.end()
    found.append((command[start:], masked[start:]))
    return [(original, shown) for original, shown in found if original.strip()]


def substitutions(command: str) -> list[str]:
    """What the line runs inside its outermost $(...) and backticks, outside quotes or within double quotes; the caller recurses."""
    masked, found, done = mask(command), [], 0
    for opening in re.finditer(r"\$\(|`[^`]*`", masked):
        if opening.start() < done:
            continue
        if opening.group(0) == "$(":
            done = closing_paren(command, opening.end() - 1) + 1
            found.append(command[opening.end():done - 1])
        else:
            done = opening.end()
            found.append(command[opening.start() + 1:done - 1])
    return found


def quoted_words(text: str) -> list[str]:
    return [unquoted(m.group(0)) for m in QUOTED.finditer(text)]


def heredoc_opening(line: str):
    """(match, kind) for the heredoc this line opens with a real << (not quoted, not in a comment) whose body is data or another language's code; else None, and the body is judged as commands."""
    comment = line.find(" #")
    spans = [m.span() for m in QUOTED.finditer(line)]
    for found in HEREDOC.finditer(line):
        if (comment != -1 and found.start() > comment) or any(a <= found.start() < b for a, b in spans):
            continue
        command = re.split(r"&&|\|\||;|\||\$\(", QUOTED.sub("''", line[:found.start()]))[-1].strip()
        if DATA_SINK.search(command):
            return found, "data"
        return (found, "code") if CODE_SINK.search(command) else None
    return None


def terminator_of(lines: list[str], number: int):
    """(match, kind, end) when the heredoc opened on this line is closed further down; an unclosed one is not a heredoc."""
    opened = heredoc_opening(lines[number])
    if not opened:
        return None
    word = opened[0].group(2)
    end = next((i for i in range(number + 1, len(lines)) if lines[i].strip() == word), None)
    return None if end is None else (opened[0], opened[1], end)


def without_heredocs(command: str) -> tuple[str, list[tuple[str, str]]]:
    """The line without data and code heredoc bodies, and each code body with the line that opened it. An unquoted delimiter still runs
    its $(...) and backticks, so those stay. The opening line, and everything after the closing delimiter, is still judged."""
    out, codes, lines, number = [], [], command.split("\n"), 0
    while number < len(lines):
        out.append(lines[number])
        opened = terminator_of(lines, number)
        if opened:
            found, kind, end = opened
            body = lines[number + 1:end]
            codes += [(lines[number], "\n".join(body))] if kind == "code" else []
            out += [] if found.group(1) else [s for line in body for s in SUBSTITUTION.findall(line)]
            out.append(";")
            number = end
        number += 1
    return "\n".join(out), codes


# the exact shapes isolate.py narrows: nothing here reads a line loosely, so anything unforeseen is not one of them
QUOTED_WORD = r"""'[^']*'|"[^"$`\\]*\""""
TEMP_WORD = r"""\$TMPDIR/[\w-][\w.-]*|"\$TMPDIR/[\w-][\w.-]*\""""
TOKEN = re.compile(rf"""(?P<gap>[ \t]+)|(?P<join>&&|\|(?!\|))|(?P<quiet>2>&1|2?>/dev/null)|(?P<to>>>?)"""
                   rf"""|(?P<word>{QUOTED_WORD}|{TEMP_WORD}|(?:~(?=/))?[\w./@%+=:,^#*?\[\]-]+)""")
SED_COMMAND = re.compile(r"s([/|#,])(?:(?!\1)[^\\\n\[]|\\.)*\1(?:(?!\1)[^\\\n\[]|\\.)*\1[gIip0-9]*"
                         r"|y([/|#,])(?:(?!\2)[^\\\n]|\\.)*\2(?:(?!\2)[^\\\n]|\\.)*\2|(?:\d+|\$)(?:,(?:\d+|\$))?[dp]")
SCRIPT_INPUT = re.compile(r"""\n*(?P<line>[^\n]*?)[ \t]*<<(?P<quote>['"]?)(?P<end>\w+)(?P=quote)\n(?P<body>(?:.*\n)*?)(?P=end)\n*""")
SCRIPT_FILE = re.compile(r"(?!-)[\w./ @+-]+\.(?:py|mjs|cjs|js|pl|rb)")
READS_CODE = {"shell", "shell_plus", "dbshell", "console", "repl"}  # arguments under which a script runs its input


def commands_of(line: str) -> list[tuple[list[str], list[str]]] | None:
    """(words, redirect targets) for each command, joined by && or |; None for anything else on the line."""
    found, pending, apart, at = [([], [])], False, True, 0
    while at < len(line):
        token = TOKEN.match(line, at)
        kind = token.lastgroup if token else None
        stuck = kind in ("word", "quiet", "to") and not apart or pending and kind not in ("gap", "word")
        if not token or stuck or token.group().startswith(("#", "=")):  # zsh: =name is a path
            return None
        if kind == "join":
            found.append(([], []))
        elif kind == "word":
            found[-1][pending].append(token.group())  # the words, or the redirect targets
        pending = kind == "to" or pending and kind == "gap"
        apart, at = kind in ("gap", "join", "to"), token.end()
    return None if pending or any(not w for w, _ in found) else found


def sed_scripts(args: list[str]) -> tuple[list[str], list[str]] | None:
    """(scripts, files) of `sed -i`, in the forms macOS and GNU read alike."""
    if args[:1] == ["-i"] and args[1:2] in (["''"], ['""']):
        args = args[2:]
    elif args[:2] == ["-i", "-e"] or args and re.fullmatch(r"-i\.\w+", args[0]):
        args = args[1:]
    else:
        return None  # macOS takes the word after a bare -i as the backup suffix
    scripts = []
    while args[:1] == ["-e"] and len(args) > 1:
        scripts, args = [*scripts, args[1]], args[2:]
    if not scripts:
        scripts, args = args[:1], args[1:]
    return (scripts, args) if scripts and args and not any(unquoted(f).startswith("-") for f in args) else None


def only_substitutes(script: str) -> bool:
    at = 0
    while at < len(script):
        command = SED_COMMAND.match(script, at)
        if not command or script[command.end():command.end() + 1] not in ("", ";"):
            return False
        at = command.end() + 1
    return bool(script)


def script_input(commands: list, fed: re.Match) -> bool:
    """`<interpreter> <script file> <words>` alone, fed a heredoc the shell passes on unread."""
    if len(commands) != 1 or commands[0][1] or not fed["quote"] and re.search(r"[$`\\]", fed["body"]):
        return False
    words = [unquoted(w) for w in commands[0][0]]
    return (len(words) > 1 and bool(re.fullmatch(r"python[0-9.]*|node|perl|ruby", words[0])) and bool(SCRIPT_FILE.fullmatch(words[1]))
            and not READS_CODE & set(words[2:]) and fed["end"] not in fed["body"].split("\n"))
