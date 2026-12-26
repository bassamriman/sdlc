#!/usr/bin/env python3
"""PreToolUse(Bash): commit only after a green check on this exact tree; ask before push, PR creation or merge, and branch delete (local or remote); deny bare force-push.

The commit gate fails closed: a crash exits 2, and hooks.json sets onFailure=block for timeouts."""
from __future__ import annotations

import ast
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

import allow
import commitscope
import fleetenv
import gates
import isolate
import notify
import shellread
import state as st
import targets

VALUE = r"""(?:[^\s"']|"[^"]*"|'[^']*')+"""
AT_COMMAND = r"(?:^|[;&|(\n]\s*|\b(?:then|do|sudo|exec|command|env)\s+)(?:\w+=\S*\s+)*"  # command position only: not text inside a quoted grep pattern
GIT = AT_COMMAND + rf"git\b(?:\s+(?:-C|-c|--git-dir|--work-tree)\s+{VALUE}|\s+-\S+)*\s+"
COMMIT = re.compile(GIT + r"commit(?![\w-])")
PUSH = re.compile(GIT + r"push\b(?P<rest>[^|&;]*)")
BRANCH_DELETE = re.compile(GIT + r"branch\b[^|&;]*\s(-d|-D|--delete)\b")
DELETES_BRANCH = re.compile(r"(^|\s)(--delete-branch|-d)(\s|=|$)")
REMOTE_DELETE = re.compile(r"(^|\s)(--delete|-d|:\S+)(\s|$)")
PR_ACTION = re.compile(AT_COMMAND + r"gh\b(?:\s+(?:-R|--repo)\s+\S+|\s+-\S+)*\s+pr\s+(?P<verb>create|new|merge)\b")  # new is gh's alias of create
CD = re.compile(r"""(?:^|(?<=[;&|(\n]))\s*cd\s+("[^"]*"|'[^']*'|[^\s;&|]+)""")
PROSE = re.compile(r"""((?:--title|--body|-t|-b)(?:\s+|=))(?:'[^']*'|"(?:[^"\\$`]|\\.)*")""")  # text gh only prints; a $(...) in it still runs
MOVES_HEAD = re.compile(GIT + r"(commit|merge|rebase|reset|cherry-pick|am|pull|checkout|switch|revert)(?![\w-])|(^|[;&|(\n]\s*)cd\s")
FORCE = re.compile(r"(^|\s)(--force|-[a-zA-Z]*f[a-zA-Z]*|\+\S+)(\s|$)")
LEASE = re.compile(r"(^|\s)--force-(?:with-lease(=\S*)?|if-includes)(?=\s|$)")  # no force by themselves
UNSPELLED = re.compile(r"[$`*?{\[]")  # a word that only the shell can tell
PYTHON = re.compile(r"python[\d.]*")
VERB_GATES = {**dict.fromkeys(("launch", "relaunch", "reset", "rename", "orchestrate", "up", "deps"), "launch"),
              "wake": "wake", "fanout": "wake", "retire": "retire", "prune": "cleanup", "cleanup": "cleanup",
              "trust": "trust"}  # trust is the owner's own yes: asked for whatever the gates say
AS_WRITTEN = re.compile(AT_COMMAND + r"""(?:\S*python[\d.]*(?:\s+-\S+)*\s+)?["']?\S*?fleet\.py["']?\s+(?P<verb>launch|relaunch|reset|rename|orchestrate|up|wake|fanout|retire|prune|cleanup|deps|trust)\b(?P<rest>[^|&;]*)""")  # main's pattern, unchanged
PLUGIN_AS_WRITTEN = re.compile(AT_COMMAND + r"""(?:\S*python[\d.]*(?:\s+-\S+)*\s+)?["']?\S*?fleet\.py["']?[ \t]+(?P<verb>plugin)\b(?P<rest>[^|&;\n]*)""")
NOT_SPELLED = "sdlc: this line does not spell out the fleet.py verb, so it is held to the strictest gate"
RELEVANT = re.compile(r"\b(git|gh|fleet\.py)\b|sdlc\.check\.json|stack\.json")


def unwrapped(line: str) -> str:
    """Wrapped lines joined, as the shell does before it reads a word."""
    return line.replace("\\\n", "")


def bare(line: str) -> str:
    """The line with wrapped lines joined whole, then quotes and backslashes gone: what a text search looks at."""
    return re.sub(r"[\"'\\]", "", unwrapped(line))


def may_call(line: str) -> bool:
    """Whether any reading of fleet_calls could find a call; spares the work on a long command that names neither."""
    text = bare(line)
    return "fleet.py" in text.lower() or "plugin" in text


def concerns(command: str) -> bool:
    """Worth judging: as written, or once quotes and wrapped lines are taken out. Either reading is enough."""
    cleaned = bare(command).replace("FLEET.PY", "fleet.py")
    return bool(RELEVANT.search(command) or RELEVANT.search(cleaned))


def decide(decision: str, reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision, "permissionDecisionReason": reason}}))


def ask(gate: str, text: str, mode: str | None, command: str) -> None:
    """A gate set to ask: a prompt where a human is there; in an unattended fleet session a refusal that names the next step."""
    if not gates.unattended(mode):
        return decide("ask", text)
    if text == NOT_SPELLED:  # nothing to wait for: the same call, written out, is judged by its own gate
        return decide("deny", f"{text}; write the verb out and run it again")
    notify.gate_blocked(gate, command)
    if gate == "plugin_update":  # nothing to save as blocked: the owner does it, or nobody
        own = Path(__file__).with_name("fleet.py")
        return decide("deny", f"{text}; nobody answers prompts in this mode, so it is denied. The owner runs it in a terminal "
                              f"of their own: python3 {own} plugin --update --run")
    decide("deny", text + gates.next_step(gate))


def gate_open(cwd: str | None) -> bool:
    """True only in a repo never initialised (no .sdlc/) or when the tree and the check definition equal the last green check's."""
    root = st.root(cwd)
    if not (root / ".sdlc").exists():
        return True
    definition = st.definition(root)
    if isinstance(definition, str):
        raise RuntimeError(definition)  # noqa: TRY004 - an initialised repo without a usable definition is a closed gate
    state = st.load(cwd)
    return state.get("checked_hash") == st.tree_hash(cwd) and state.get("checked_definition") == st.fingerprint(definition)


def merges_definition(command: str, cwd: str | None) -> bool:
    """A fleet session is merging from a branch that changes the tracked check definition: that PR is a human's to merge."""
    if not any(pr.group("verb") == "merge" for _, pr in pr_actions(command)) or not os.environ.get("SDLC_AGENT_NAME"):
        return False
    tip = st.base_tip(st.load(cwd), cwd)
    return bool(tip and st.git(st.root(cwd), "diff", "--name-only", f"{tip}...HEAD", "--", st.DEFINITION).strip())


def diagram_missing(cwd: str | None) -> bool:
    """With gates.diagram=require: a commit that touches source must also carry an updated docs/arch/ diagram (archdiff.py)."""
    if gates.current()["diagram"] != "require":
        return False
    changed = st.changed_paths(st.root(cwd))
    touches_code = any(p.rsplit(".", 1)[-1] in ("py", "ts", "tsx", "js", "jsx", "java", "scala", "kt", "go", "rs") for p in changed)
    return touches_code and not any(p.startswith("docs/arch/") for p in changed)


RECORD_TEMPLATE = """Commit message body must carry the design record:
  Assumptions:
  - <each assumption the change relies on, or: none>
  Design: docs/design/<branch>.md (entity, flow, state and API diagrams for what this change touches; updated in this commit)
  Pitfalls:
  - fixed: <hazard> at <file:line>
  - deferred: <hazard>, because <reason>   (or: none)"""
MESSAGE_FILE = re.compile(r"(?:-F|--file)[= ]\s*(\S+)")
SOURCE_EXT = ("py", "ts", "tsx", "js", "jsx", "java", "scala", "kt", "go", "rs")


def commit_message(command: str, cwd: str | None) -> str:
    """The message as the commit will see it: the command text (-m and heredocs) plus any -F file."""
    found = MESSAGE_FILE.search(command)
    if not found:
        return command
    path = Path(cwd or ".") / found.group(1).strip("'\"")
    return command + (path.read_text() if path.exists() else "")


def record_missing(command: str, cwd: str | None) -> list[str]:
    """Sections the commit message lacks; amending without a new message and a gate set to off are exempt."""
    if gates.current().get("record") == "off" or "--no-edit" in command:
        return []
    text = commit_message(command, cwd)
    missing = [s for s in ("Assumptions:", "Pitfalls:") if s not in text]
    changed = st.changed_paths(st.root(cwd))
    if any(p.rsplit(".", 1)[-1] in SOURCE_EXT for p in changed):
        if "Design:" not in text:
            missing.append("Design:")
        elif not any(p.startswith("docs/design/") for p in changed):
            missing.append("an updated docs/design/ file in this commit")
    return missing


STALE_TREE = "sdlc: tree changed since the last green check (or the check definition did). Run /sdlc:check, then commit."
NO_DIAGRAM = "sdlc: this epic requires an architecture diagram of the diff in every commit. Run archdiff.py, git add docs/arch/, then commit."
FLEET_SESSION = ("SDLC_AGENT_NAME", "SDLC_AGENT_WORKSPACE", "SDLC_FLEET_ROOT")


def bypass(how: str) -> str:
    """A fleet session cannot set a variable of its own hooks, so it is not told to."""
    return "" if any(os.environ.get(name) for name in FLEET_SESSION) else how


def tree_problems(command: str, cwd: str | None) -> list[str]:
    """Each commit of the line is judged by the repository it goes to: green there, and of everything that was checked."""
    found, ends = [], time.monotonic() + commitscope.REPLAY_S  # one limit for every commit of the line
    for folder, commit in commitscope.judged(command, cwd):
        part = STALE_TREE if not gate_open(str(folder)) else None if commit.dry else commitscope.partial(folder, commit, ends)
        found += [part] if part and part not in found else []
    return found


def commits(command: str) -> bool:
    return commitscope.runs_commit(command, COMMIT)


def every_line(command: str) -> list[str]:
    """The line itself, then what it gives something else to run."""
    return [command, *commitscope.handed(command)]


def pr_actions(command: str) -> list[tuple[str, re.Match]]:
    """(line, its first PR action) for each of them that has one."""
    return [(line, found) for line in every_line(command) if (found := PR_ACTION.search(line))]


def commit_problems(command: str, cwd: str | None) -> list[str]:
    """Every reason to refuse this commit, in the order in which to fix them: the check runs over what the others add."""
    if not commits(command) or gates.current()["commit"] == "off":
        return []
    missing = record_missing(command, cwd)
    found = [f"sdlc: commit lacks {', '.join(missing)}.\n{RECORD_TEMPLATE}"] if missing else []
    found += [NO_DIAGRAM] if diagram_missing(cwd) else []
    try:
        found += tree_problems(command, cwd)
    except Exception as exc:  # fail closed: an unreadable repo must not let a commit through
        found.append(f"sdlc: commit gate could not run ({exc}); fix the repo{bypass(' or set SDLC_GATE=off')}")
    return found


KEYS = "|".join(st.RECORDS)
STATE_FILE = r"(?:(?:\S*/)?\.sdlc/state\.json|(?<![\w./-])state\.json)"  # the record file, by its folder or bare inside it; not /tmp/state.json
RECORD_WRITE = re.compile(
    rf"state\.py\W+(?:(?:set|unset)\W+(?:{KEYS})\b|reviewed\b|mark-checked\b)"  # the CLI forms
    rf"|(?:>>?|\btee\b(?:\s+-a)?)\s*[\"']?{STATE_FILE}"  # a redirect or tee into the file
    rf"|\b(?:sed\s+-i|perl\s+-pi)\b[^|;&]*{STATE_FILE}|\b(?:cp|mv|install|ln)\b[^|;&]*(?:{STATE_FILE}|\.sdlc/?)[\"']?\s*(?:[;&|]|$)"  # an in-place edit, or the file or its folder as destination
    , re.IGNORECASE)  # the macOS disk ignores case: STATE.JSON opens state.json
CODE_FORGE = re.compile(rf"\b(?:mark_checked|record_review)\b|\bimport\s+state\b|\bfrom\s+state\b|\b(?:{KEYS})\b|checked_")  # judged on the code body only
WRITE_SIGN = re.compile(r"open\([^)]*,\s*[\"'][wa]|\.write|\bdump\b|write_text|os\.(?:replace|rename)|shutil\.")
HEREDOC_BODY = re.compile(r"(?:\$\(\s*cat\s*)?(?P<open><<)-?\s*(?P<quote>[\"']?)(?P<end>\w+)(?P=quote)(?P<rest>[^\n]*)\n(?P<body>.*?)\n(?P=end)\b[^\n]*", re.S)
SORT_FLAGS = r"sort(?:[ \t]+-[bdfnru]+)*"  # -o and --output write a file, --compress-program runs one
SAFE_SORT = SORT_FLAGS + r"[ \t]*(?=\||$)"
READING_HOOK = re.compile(r"\s*(?:cd\s+\S+\s*&&\s*)?(?:cat|less|head|tail|grep|wc|ls|git\s+(?:add|diff|show|log|status|blame|commit))\b[^;&<>$`|]*(?:\|\s*(?:(?:head|tail|wc|grep)\b[^;&<>$`|]*|" + SAFE_SORT + r"))*$")  # no rg (--pre) and no sed (e command): either can run a program
READ_FILES = r"(?:[ \t]+(?!-)[\w./-]+)+"
READ_WORD = r"""(?:'[^']*'|"(?:[^"$`\\]|\\.)*"|[\w./@%+,:^-][\w./@%+=,:^-]*)"""  # no pattern, no variable, nothing zsh expands
READ_WORDS = rf"(?:[ \t]+{READ_WORD})*"
READ_PIPE = (rf"(?:(?:head|tail|wc)(?:[ \t]+-[nlc]?\d*|[ \t]+\d+)*|cut(?:[ \t]+-[cdf]{READ_WORD}?|[ \t]+[\d,-]+)*|grep{READ_WORDS}|"
             + SORT_FLAGS + r")")
READ_PART = (rf"""(?:sed[ \t]+-n[ \t]+(?:\d+,\d+p|'\d+,\d+p'|"\d+,\d+p"){READ_FILES}"""  # one line range: any other sed script can run a program
             rf"|(?:cat|ls|head|tail|wc|grep){READ_WORDS})"  # none of them writes a file or runs a program, whatever its options
             rf"(?:[ \t]*\|[ \t]*{READ_PIPE})*(?:[ \t]+(?:2>&1|2?>/dev/null)(?![^ \t;&|]))*")
READS = rf"{READ_PART}(?:[ \t]*(?:&&|;|\|\|)[ \t]*{READ_PART})*[ \t]*"
READ_LINE = re.compile(rf"(?:cd[ \t]+[\w./][\w./-]*[ \t]*&&[ \t]*)?{READS}\n*")
NOTE_LINE = re.compile(  # a quoted heredoc into a text file, then reads
    r"cat[ \t]*>[ \t]*(?P<file>[\w./-]+\.(?:md|txt))[ \t]*<<'(?P<end>\w+)'\n(?:(?!(?P=end))[^\n]*\n)*(?P=end)(?:\n+" + READS + r")?\n*")
SEGMENT_END = re.compile(r"&&|\|\||;|\n")
QUIET = re.compile(r"\s*(?:\d?>\s*/dev/null|2>&1)")


def without_fed_text(command: str) -> str:
    """The line less what each heredoc feeds a command. The rest of its opening line stays, as it may pipe into a shell, and so
    does what an unquoted word leaves running. A `<<` in quotes or in a comment opens nothing."""
    shown, out, kept, at = shellread.mask(command), [], 0, 0
    while found := HEREDOC_BODY.search(command, at):
        at = found.start("open") + 2
        if found.start("open") < kept or shown[found.start("open"):at] != "<<":
            continue
        runs = [] if found["quote"] else shellread.substitutions(found["body"].replace("'", " ").replace('"', " "))
        out += [command[kept:found.start()], found["rest"], *(f"\n{inner}" for inner in runs)]
        kept = at = found.end()
    return "".join(out) + command[kept:]


def line_parts(line: str) -> list[str]:
    """The commands of a line, split where the shell splits them: a newline or `;` inside quotes splits nothing."""
    shown, cuts = shellread.mask(line), [0]
    for end in SEGMENT_END.finditer(shown):
        cuts += [end.start(), end.end()]
    cuts.append(len(line))
    return [part for start, stop in zip(cuts[::2], cuts[1::2]) if (part := line[start:stop].strip())]


def only_reads_the_hook(command: str, cwd: str) -> bool:
    """Every command in the line is a plain read or a commit, so naming reviewrec.py cannot run it."""
    if READ_LINE.fullmatch(command):
        return True
    note = NOTE_LINE.fullmatch(command)
    if note and may_write(note["file"], cwd):
        return True
    parts = line_parts(QUIET.sub("", without_fed_text(command)))
    return all(READING_HOOK.match(part) or re.fullmatch(r"cd\s+\S+", part) for part in parts)


CODE_WRITE = re.compile(rf"(?:python[\d.]*|node|ruby|perl)\b.*?(?:\s-[ce]\b|<<)")


# a state.json with no folder of its own in front: a search, a join or a bare open can all reach the record by it
BARE_RECORD = re.compile(r"(?<![\w.-])(?<![\w-]/)state\.json|state[\"']\s*\+", re.IGNORECASE)


# The record guard reads every line as it always did. Only a line that is wholly one of the shapes below, where a record is
# named in nothing but text, is let through: a bus message, a commit message, or Python that shows what it writes.
CD_FIRST = r"(?:cd[ \t]+(?P<folder>[\w./][\w./-]*)[ \t]*&&[ \t]*)?"
TAIL = r"(?:[ \t]+2>&1)?\n*"


def fed_text(name: str, line: str = r"[^\n]") -> str:
    """A quoted heredoc, closed by the first line that starts with its word: the shell passes the body on unread."""
    return rf"<<'(?P<{name}>\w+)'\n(?:(?!(?P={name})){line}*\n)*(?P={name})"


NO_PAREN = r"[^)\n]"


def quoted_text(name: str) -> str:
    """Inside $( ) the body holds no ): macOS bash would close the substitution there and run what follows."""
    return rf"""(?:'[^']*'|"(?:[^"$`\\]|\\.)*"|"\$\(cat {fed_text(name, NO_PAREN)}\n\)")"""


BUS_SEND = re.compile(
    CD_FIRST + r"""(?:/usr/bin/)?python3[ \t]+(?:(?:[\w./-]*/)?bus\.py|"(?:\$\{CLAUDE_PLUGIN_ROOT\}|[\w./-]*)/scripts/bus\.py")"""
    + r"[ \t]+send[ \t]+[\w.-]+[ \t]+" + quoted_text("sent") + TAIL)
COMMIT_TEXT = re.compile(
    CD_FIRST + r"(?:git add(?:[ \t]+[\w./-]+)+[ \t]*&&[ \t]*)?git(?:[ \t]+-C[ \t]+[\w./-]+)?[ \t]+commit(?:[ \t]+-q)?"
    + rf"(?:(?:[ \t]+-m[ \t]+(?:'[^']*'|\"(?:[^\"$`\\]|\\.)*\"))+|[ \t]+-m[ \t]+{quoted_text('message')}|[ \t]+-F[ \t]+-[ \t]+{fed_text('file')})" + TAIL)
PYTHON_CODE = re.compile(
    CD_FIRST + r"""(?:/usr/bin/)?python3(?:[ \t]+-c[ \t]+(?P<code>'[^']*'|"(?:[^"$`\\]|\\["\\])*")"""
    + r"""|(?:[ \t]+-)?[ \t]*<<(?P<quote>['"])(?P<end>\w+)(?P=quote)\n(?P<body>(?:.*\n)*?)(?P=end))""" + TAIL)

SAFE_SYNTAX = (ast.Module, ast.Import, ast.ImportFrom, ast.alias, ast.Assign, ast.AugAssign, ast.Expr, ast.Assert, ast.If, ast.For,
               ast.With, ast.withitem, ast.Name, ast.Constant, ast.JoinedStr, ast.FormattedValue, ast.BinOp, ast.BoolOp, ast.UnaryOp,
               ast.Compare, ast.IfExp, ast.Call, ast.keyword, ast.Attribute, ast.Subscript, ast.Slice, ast.List, ast.Tuple, ast.Dict,
               ast.Set, ast.ListComp, ast.GeneratorExp, ast.comprehension, ast.expr_context, ast.operator, ast.boolop, ast.unaryop, ast.cmpop)
SAFE_MODULES = {"json", "re"}
SAFE_CALLS = {"open", "Path", "print", "len", "str", "int", "repr", "list", "dict", "sorted", "range", "enumerate", "min", "max", "sum"}
SAFE_METHODS = {"read", "read_text", "readlines", "write", "write_text", "replace", "split", "splitlines", "join", "strip", "lstrip", "rstrip", "startswith",
                "endswith", "count", "index", "find", "format", "get", "items", "keys", "values", "append", "sub", "search", "findall",
                "match", "escape", "load", "loads", "dump", "dumps", "exists", "group", "lower", "upper"}
SAFE_ATTRIBUTES = {"S", "M", "I", "DOTALL", "MULTILINE", "parent", "name"}
RECORD_FILES = {"state.json", "fleet.json"}
RECORD_CALLS = re.compile(r"\b(?:mark_checked|record_review)\b")
PLAIN_PATH = re.compile(r"[\w./ +@-]+", re.ASCII)  # the macOS disk folds other letters onto these: U+017F opens .sdlc
NEW_FILE = re.compile(r"(?:.*/)?(?:[^/]+\.(?:md|txt)|test_\w+\.py)")  # a new file of another name could be imported
CODING_COMMENT = re.compile(r"#[^\n]*coding[:=]")  # only a newline ends a comment for Python
UNPRINTABLE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]")  # honest code holds none


def safe_import(node: ast.AST) -> bool:
    if isinstance(node, ast.Import):
        return all(a.name in SAFE_MODULES and not a.asname for a in node.names)
    if isinstance(node, ast.ImportFrom):
        return node.module == "pathlib" and not node.level and all(a.name == "Path" and not a.asname for a in node.names)
    return True


def safe_names(nodes: list) -> bool:
    """Nothing but the listed calls and methods, and no name that could stand for another function."""
    called = {id(n.func) for n in nodes if isinstance(n, ast.Call)}
    stored = {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    if stored & (SAFE_CALLS | SAFE_MODULES) or any(n.startswith("_") for n in stored):
        return False
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if not (node.id in SAFE_CALLS if id(node) in called else node.id in stored | SAFE_MODULES):
                return False
        elif (isinstance(node, ast.Attribute) and node.attr not in (SAFE_METHODS if id(node) in called else SAFE_ATTRIBUTES)
              or isinstance(node, ast.Call) and not isinstance(node.func, (ast.Name, ast.Attribute))):
            return False
    return True


def literal_path(node: ast.AST, bound: dict) -> str | None:
    if isinstance(node, ast.Name):
        return bound.get(node.id)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Path" and len(node.args) == 1 and not node.keywords:
        node = node.args[0]
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def bound_paths(nodes: list) -> dict:
    """Names assigned once, to a literal path."""
    stores = [n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)]
    plain = {n.targets[0].id: literal_path(n.value, {}) for n in nodes
             if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)}
    return {name: path for name, path in plain.items() if path is not None and stores.count(name) == 1}


def written_paths(nodes: list) -> list | None:
    """Every file the code writes, None for one it does not spell out; None altogether for a call that cannot be read."""
    bound, found = bound_paths(nodes), []
    for node in (n for n in nodes if isinstance(n, ast.Call)):
        if isinstance(node.func, ast.Attribute):
            if node.func.attr == "replace" and len(node.args) != 2:
                return None  # Path.replace moves a file
            if node.func.attr == "write_text":
                found.append(literal_path(node.func.value, bound))
        elif node.func.id == "open":
            options = {k.arg: k.value for k in node.keywords}
            mode = node.args[1] if len(node.args) > 1 else options.get("mode", ast.Constant(value="r"))
            if not node.args or len(node.args) > 2 or set(options) - {"mode", "encoding", "errors", "newline"} or not isinstance(mode, ast.Constant):
                return None
            if set("wax+") & set(str(mode.value)):
                found.append(literal_path(node.args[0], bound))
    return found


def may_write(path: str, folder: str) -> bool:
    """A file that is there already, or a new one nothing imports by itself, and no record by any name."""
    if not PLAIN_PATH.fullmatch(path) or ".vol" in path.split("/"):  # /.vol/<device>/<inode> names any file
        return False
    target = os.path.realpath(os.path.join(folder, path))
    if os.path.basename(target).lower() in RECORD_FILES or "/.sdlc/" in target.lower():
        return False
    if not os.path.exists(target):
        return bool(NEW_FILE.fullmatch(target))
    return os.path.isfile(target) and os.stat(target).st_nlink == 1  # a hard link may be the record


def imports_first(tree: ast.Module) -> bool:
    """Every import is at the top, so none can load what the code has just written."""
    imports = (ast.Import, ast.ImportFrom)
    leading = 0
    while leading < len(tree.body) and isinstance(tree.body[leading], imports):
        leading += 1
    return sum(isinstance(n, imports) for n in ast.walk(tree)) == leading


def harmless_python(code: str, folder: str) -> bool:
    """The code can only read, or write files it names that are no record. Anything not on the lists above fails."""
    if CODING_COMMENT.search(code) or UNPRINTABLE.search(code):
        return False
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return False
    nodes = list(ast.walk(tree))
    if not all(isinstance(n, SAFE_SYNTAX) and safe_import(n) for n in nodes) or not imports_first(tree) or not safe_names(nodes):
        return False
    written = written_paths(nodes)
    if written is None or not all(path is not None and may_write(path, folder) for path in written):
        return False
    return bool(written) or not RECORD_CALLS.search(code)


def moves_elsewhere(folder: str, cwd: str) -> bool:
    """A `cd` the guard could resolve to another folder than the shell does. CDPATH and shell options can lead a bare name away,
    and `name/..` is dropped by text: only an existing folder written with ./ or as an absolute path holds."""
    if not folder:
        return False
    if not folder.startswith(("./", "/")) or {"..", ".vol"} & set(folder.split("/")):
        return True
    return not os.path.isdir(os.path.join(cwd, folder))


TEXT_WORD = r"""(?:'[^']*'|"(?:[^"$`\\]|\\.)*"|[\w./@%+=:,^-]+)"""
NAMING_LINE = re.compile(  # grep and echo run nothing and, with no redirect, write nothing
    CD_FIRST + rf"(?:grep|echo)(?:[ \t]+{TEXT_WORD})*(?:[ \t]*\|[ \t]*(?:head|tail|wc)(?:[ \t]+-[nlc]?\d*|[ \t]+\d+)*)*" + TAIL)


def only_names(command: str) -> bool:
    """The whole line is a shape that can only show or send text: whatever it names, it does none of it."""
    return bool(NAMING_LINE.fullmatch(command) or BUS_SEND.fullmatch(command))


def only_text(command: str, cwd: str) -> bool:
    """The whole line is a shape in which naming a record cannot write one."""
    if BUS_SEND.fullmatch(command) or COMMIT_TEXT.fullmatch(command):
        return True
    found = PYTHON_CODE.fullmatch(command)
    if not found or moves_elsewhere(found["folder"], cwd):
        return False
    if found["code"] is None:
        if found["end"] in found["body"].split("\n"):
            return False  # the shell closes the heredoc there, and runs what follows
        code = found["body"]
    else:
        code = found["code"][1:-1]
        code = re.sub(r'\\(["\\])', r"\1", code) if found["code"].startswith('"') else code
    return harmless_python(code, os.path.join(cwd, found["folder"] or ""))


def names_record(command: str, body: str, cwd: str) -> bool:
    """Whether code that writes may be writing the record. Only a name that is plainly the project's own (data/state.json, game_state.json) is not."""
    if ".sdlc" in command.lower() or ".sdlc" in cwd.lower():
        return bool(re.search(r"state[\"']?\s*\+|\.sdlc\b.*\bstate|state\.json", body, re.IGNORECASE))
    return bool(BARE_RECORD.search(body))


def code_writes(body: str) -> bool:
    return bool(WRITE_SIGN.search(body)) or shellread.moves_file(body)


def forges_record(command: str, cwd: str = "") -> bool:
    """check.py records a green tree and the reviewer hook records a review; a command shaped like a write of either record is a forgery attempt.
    Reading state.json, or naming a key in other work (grep, a commit message, a test filter), is not."""
    if only_text(command, cwd):
        return False
    code = CODE_WRITE.search(command)
    body = command[code.end():] if code else ""
    runs_hook = "reviewrec.py" in command and not only_reads_the_hook(command, cwd)  # the hook runs it, never a command: its payload is whatever stdin says
    if code and "fleet.json" in body.lower() and code_writes(body):
        return True  # the live gates: an agent does not write what it is gated by
    return runs_hook or bool(RECORD_WRITE.search(command)) or bool(code and (CODE_FORGE.search(body) or (names_record(command, body, cwd) and code_writes(body))))


DEFINITION_PATH = r"""(?:[^\s;&|<>"']*/)?(?:sdlc\.check\.json|\.sdlc/stack\.json)"""
BARE_STACK = r"(?<![\w./-])stack\.json"  # the same file, named from inside .sdlc/


def shell_writes(name: str) -> str:
    """The shell forms that change the file: a redirect or tee into it, an edit, removal or move of it, or a copy onto it."""
    target = rf"""["']?(?:{name})(?![\w.-])["']?"""
    return (rf"(?:>>?\|?|\btee\b(?:\s+-a)?)\s*{target}"
            rf"|\b(?:rm|mv|truncate|sed\s+-i|perl\s+-p?i)\b[^;&|\n]*?{target}"
            rf"|\b(?:cp|install|ln)\b[^;&|\n]*\s{target}\s*(?:[;&|\n]|$)"
            rf"|\bgit\b[^;&|\n]*?\s(?:checkout|restore)\b[^;&|\n]*?{target}"
            rf"|\bof={target}")


SHELL_BODY = re.compile(r"""(?:\b(?:ba|z|da)?sh(?:\s+-\w+)*\s+-\w*c|\beval)\s+(["'])(.*?)\1""", re.DOTALL)  # a quoted string a shell will run


def writes_definition(command: str) -> bool:
    """A shell command or interpreter body that changes what the check gate runs. Heredoc data and quoted prose are not commands."""
    line, fed = shellread.without_heredocs(command)
    names = [DEFINITION_PATH] + ([BARE_STACK] if ".sdlc" in command.lower() else [])
    unquoted = shellread.QUOTED.sub(lambda m: "''" if " " in m.group(0) else m.group(0), line)
    unquoted = "\n".join([unquoted] + [body for _, body in SHELL_BODY.findall(line)])
    bodies = [body for _, body in fed] + [body for body, _ in isolate.code_bodies(command, ".")]
    writing = [body for body in bodies if shellread.WRITE_SIGN.search(body) or shellread.moves_file(body)]
    return any(re.search(shell_writes(n), unquoted, re.IGNORECASE) or any(re.search(n, body, re.IGNORECASE) for body in writing) for n in names)


def other_head(arguments: str, cwd: str | None) -> bool:
    """gh is asked to open the PR from a branch other than the one checked out. Unreadable arguments count as another."""
    try:
        words = shlex.split(arguments)
    except ValueError:
        return True
    named = [w.partition("=")[2] for w in words if w.startswith(("--head=", "-H="))]
    named += [words[i + 1] if i + 1 < len(words) else "" for i, w in enumerate(words) if w in ("--head", "-H")]
    named += [w[2:] for w in words if w.startswith("-H") and len(w) > 2 and w[2] != "="]
    if not named:
        return False
    current = st.git(st.root(cwd), "rev-parse", "--abbrev-ref", "HEAD").strip()
    return any(n != current for n in named)


def without_own_cd(command: str, cwd: str | None) -> str:
    """One `cd` into this same repository moves nothing the review record speaks for; any other `cd` stays, and counts as a move."""
    found = list(CD.finditer(command))
    if len(found) != 1:
        return command
    target = Path(cwd or ".") / os.path.expanduser(found[0].group(1).strip("'\""))
    if not target.is_dir() or st.root(str(target)) != st.root(cwd):
        return command
    return command[:found[0].start()] + " true " + command[found[0].end():]


def moving_command(command: str, cwd: str | None) -> str | None:
    """The command on this line that moves HEAD or leaves the repository, as written; None when there is none."""
    searched = PROSE.sub(r"\1''", without_own_cd(command, cwd))
    found = MOVES_HEAD.search(searched)
    if not found:
        return None
    return re.split(r"[;&|)\n]", re.sub(r"\A[;&|(\s]+", "", searched[found.start():]), maxsplit=1)[0].strip()


def unreviewed(cwd: str | None) -> str | None:
    """Why the review record does not vouch for what is checked out now."""
    state, head = st.load(cwd), st.head_sha(cwd)
    reviewed = state.get("reviewed_head")
    if not reviewed or not head:
        return "no review is recorded: run /sdlc:review, then open the PR"
    if reviewed != head:
        return f"the review covered {reviewed[:7]} and HEAD is {head[:7]}: run /sdlc:review over the new commits, then open the PR"
    if state.get("reviewed_tree") != st.tree_hash(cwd):
        return "there are uncommitted changes since the review: commit or drop them, then run /sdlc:review"
    return None


def review_refusal(command: str, cwd: str | None) -> str | None:
    """With gates.review=require: a PR is opened only for the HEAD the last /sdlc:review recorded (written only by reviewrec.py on SubagentStop)."""
    opening = next(((line, pr) for line, pr in pr_actions(command) if pr.group("verb") != "merge"), None)
    if not opening or gates.current()["review"] != "require":
        return None
    line, pr = opening
    if other_head(line[pr.end():], cwd):
        return "gh is given another branch in --head (or arguments that cannot be read): open the PR from the reviewed branch, checked out"
    moved = moving_command(command, cwd) or moving_command(line, cwd)
    if moved is not None:
        return f"`{moved}` can move HEAD or leave the repository on the same line: run gh pr create on its own, from the reviewed branch"
    return unreviewed(cwd)


def behind_base(command: str, cwd: str | None) -> bool:
    """A fleet agent's gh pr merge needs a branch that contains the base tip and a check run against that tip (rebase, then /sdlc:check).
    An unknown base is not reported, so a repo without a recorded base is never blocked."""
    merging = any(pr.group("verb") == "merge" for _, pr in pr_actions(command))
    if not merging or not os.environ.get("SDLC_AGENT_NAME") or os.environ["SDLC_AGENT_NAME"] == "orchestrator":
        return False
    state = st.load(cwd)
    tip = st.base_tip(state, cwd)
    if not tip:
        return False
    contains = subprocess.run(["git", "merge-base", "--is-ancestor", tip, "HEAD"], cwd=st.root(cwd), capture_output=True).returncode == 0
    return not contains or state.get("checked_base") != tip


def fleet_at(words: list[str]) -> int | None:
    """Where the command runs fleet.py, by itself or by an interpreter; a script the shell spells counts before `plugin`.
    One pass: whether an interpreter came before is carried along."""
    interpreted = False
    for at, word in enumerate(words):
        name = os.path.basename(word)
        if name.lower() == "fleet.py":  # the usual macOS disk opens it under any case
            if at == 0 or interpreted:
                return at
        elif interpreted and "$" in word and words[at + 1:at + 2] == ["plugin"]:
            return at
        interpreted = interpreted or "$" in word or name == "uv" or bool(PYTHON.fullmatch(name))
    return None


def fleet_calls(line: str) -> list[list[str]]:
    """The words after fleet.py for each command of the line that runs it, read as the shell reads them."""
    if not may_call(line):
        return []
    calls = []
    text = commitscope.without_written(unwrapped(line))  # a file nothing names again left out
    for part in (text, *(body for _, body in commitscope.FED.findall(text))):
        for command, _ in fleetenv.commands(part):
            words = command.words
            found = fleet_at(words)
            if found is not None:
                calls.append(words[found + 1:])
    # a floor: what the line shows as it stands is judged whatever the words say
    readings = [line, line.replace("\\\n", " ")] if "\\\n" in line else [line]  # a wrapped update is read joined as well
    for written in filter(None, (AS_WRITTEN.search(line), *(m for text in readings for m in PLUGIN_AS_WRITTEN.finditer(text)))):
        calls.append([written.group("verb"), *written.group("rest").split()])
    return calls


def call_gate(words: list[str]) -> str | None:
    """The gate one call acts under; a dry run (no --run) acts on nothing."""
    if not words:
        return None
    verb, rest = words[0], words[1:]
    if UNSPELLED.search(verb):
        return "trust"
    if verb == "plugin":  # it changes every fleet's code, so a word the shell may turn into --run counts as one
        return "plugin_update" if any(w == "--run" or UNSPELLED.search(w) for w in rest) else None
    if "--run" not in rest:
        return None
    if verb == "retire" and "--delete-clone" in rest:
        return "clone_delete"
    return VERB_GATES.get(verb)


def fleet_gate(command: str) -> str | None:
    """The first gate that a fleet.py call of the line acts under."""
    return next(filter(None, map(call_gate, fleet_calls(command))), None)


def fleet_asked(command: str, gate: dict) -> tuple[str, str] | None:
    """The first call of the line whose gate asks."""
    for words in fleet_calls(command):
        acting = call_gate(words)
        if acting and (acting == "trust" or gate[acting] == "ask"):
            return acting, NOT_SPELLED if UNSPELLED.search(words[0]) else f"sdlc: confirm fleet action ({acting} gate)"
    return None


def gate_asked(command: str, gate: dict) -> tuple[str, str] | None:
    """The first gate set to ask that this command acts under, with the question to put; None when none does."""
    if found := fleet_asked(command, gate):
        return found
    pushed = pushes(command)
    first = PUSH.search(command)  # read to the next operator too: a $(...) may hold newlines before --delete
    if any(REMOTE_DELETE.search(rest) for rest in [*pushed, *([first.group("rest")] if first else [])]) and gate["branch_delete"] == "ask":
        return "branch_delete", "sdlc: confirm remote branch delete"
    if pushed and gate["push"] == "ask":
        return "push", "sdlc: confirm push"
    pr = PR_ACTION.search(command)
    merging = bool(pr) and pr.group("verb") == "merge"
    if merging and DELETES_BRANCH.search(command) and gate["merge"] != "ask" and gate["branch_delete"] == "ask":
        return "branch_delete", "sdlc: confirm branch delete (gh pr merge --delete-branch)"
    if pr and gate["merge" if merging else "pr"] == "ask":
        return ("merge", "sdlc: confirm PR merge") if merging else ("pr", "sdlc: confirm PR action (gh may push the branch first)")
    if BRANCH_DELETE.search(command) and gate["branch_delete"] == "ask":
        return "branch_delete", "sdlc: confirm branch delete"
    return None


def command_lines(command: str) -> list[str]:
    """The command with continued lines joined, cut at the newlines the shell acts on."""
    lines, start, joined = [], 0, command.replace("\\\n", "")
    for newline in re.finditer("\n", shellread.mask(joined)):
        lines.append(joined[start:newline.start()])
        start = newline.end()
    return [*lines, joined[start:]]


def pushes(command: str) -> list[str]:
    """The arguments of every push, read twice: each as written, up to its newline, and line by line with continued lines joined.
    A join can hide a push behind a comment, and a line cut can hide an argument; neither hides it from both readings."""
    written = [re.split(r"(?<!\\)\n", found.group("rest"))[0].replace("\\\n", "") for found in PUSH.finditer(command)]
    return written + [found.group("rest") for line in command_lines(command) for found in PUSH.finditer(line)]


def forced(command: str) -> bool:
    if any(FORCE.search(LEASE.sub(" ", found.group("rest"))) for found in PUSH.finditer(command)):
        return True  # as written, to the next operator: a continued argument on a later line counts
    return any(FORCE.search(rest) or allow.forcing(rest) for rest in (LEASE.sub(" ", r) for r in pushes(command)))


def confirmations(command: str, mode: str | None, cwd: str) -> None:
    """Human gates, from fleet.json or SDLC_GATES; the bare force-push denial never relaxes."""
    gate, lines = gates.current(), every_line(command)
    if any(map(forced, lines)):  # refused whatever else is on the line
        return decide("deny", allow.lease_problem("--force") or "sdlc: bare force-push denied; use --force-with-lease")
    leased = next(filter(None, map(allow.lease_problem, (rest for line in lines for rest in pushes(line)))), None)
    problem = leased or targets.problem(command, cwd)
    if problem:
        return decide("deny", problem)
    asked = next(filter(None, (gate_asked(line, gate) for line in lines)), None)
    if asked:
        return ask(asked[0], asked[1], mode, command)
    cleared = allow.actions(command, cwd) if gates.live() else None
    if cleared and all(gate[action] == "auto" for action in cleared):
        decide("allow", f"sdlc: {' and '.join(cleared)} is auto in {os.environ['SDLC_FLEET_ROOT']}/.sdlc/fleet.json")


def _main() -> int:
    event = json.load(sys.stdin)
    command = event.get("tool_input", {}).get("command", "")
    if os.environ.get("SDLC_GATE") == "off" or only_names(command) or not (concerns(command) or forges_record(command, event.get("cwd") or "")):
        return 0
    problems = commit_problems(command, event.get("cwd"))
    if problems:
        print("\n".join(problems), file=sys.stderr)
        if not re.match(r"\s*git\b[^;&|]*\bcommit\b", command):  # the hook denies the whole call before any part of it runs
            print("sdlc: nothing in this command ran, including any git add before the commit; run the git add on its own, then check, then commit.", file=sys.stderr)
        return 2
    if COMMIT_TEXT.fullmatch(command):
        return 0  # one commit and its message: what the message names is not run
    if forges_record(command, event.get("cwd") or ""):
        decide("deny", "sdlc: the check and review records are written only by check.py and the reviewer agent's result; run /sdlc:check or /sdlc:review instead of writing them")
        return 0
    if os.environ.get("SDLC_AGENT_NAME") and writes_definition(command):
        decide("deny", "sdlc: sdlc.check.json and .sdlc/stack.json define the check and agents do not write them: a change goes through a PR a human merges (stack.json: /sdlc:init writes it)")
        return 0
    unvouched = review_refusal(command, event.get("cwd"))
    if unvouched:
        decide("deny", f"sdlc: this epic requires a review of the current HEAD before a PR: {unvouched}")
        return 0
    if behind_base(command, event.get("cwd")):
        decide("deny", "sdlc: the base moved past your branch or your last check: /sdlc:rebase, /sdlc:check, then merge")
        return 0
    if merges_definition(command, event.get("cwd")):
        ask("merge", "sdlc: this branch changes sdlc.check.json, so a human merges its PR", event.get("permission_mode"), command)
        return 0
    confirmations(command, event.get("permission_mode"), event.get("cwd") or os.getcwd())
    return 0


def main() -> int:
    try:
        return _main()
    except Exception as exc:  # a crash must block, not rely on the host's onFailure
        print(f"sdlc: guard could not run ({exc}){bypass('; set SDLC_GATE=off to bypass')}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    import hooktime

    sys.exit(hooktime.timed("guard", main))
