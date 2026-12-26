"""Which repository each `git commit` on a line goes to, and what it would record, so a commit of only a part of the checked
files is told apart from a commit of all of them. The repository's own index is only read: staging is replayed on a copy.
Python 3.9+."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

import shellread
import state as st
from fleetenv import SPAWNS, commands, shell_strings, words_of

VALUE_LETTERS = "mFCct"
VALUE_OPTIONS = frozenset({"--message", "--file", "--reuse-message", "--reedit-message", "--author", "--date", "--fixup", "--squash",
                           "--trailer", "--template", "--cleanup"})
UNTOLD_OPTIONS = frozenset({"--patch", "--interactive", "--pathspec-from-file"})  # the line does not say what goes in
ADD_FLAGS = frozenset({"-A", "-u", "-f", "-N", "-v", "--all", "--update", "--force", "--intent-to-add", "--verbose", "--renormalize", "--"})
STAGES = frozenset({"rm", "mv", "reset", "restore", "checkout", "switch", "apply", "stash", "merge", "rebase", "cherry-pick", "read-tree", "update-index"})
SHOWN = 3
REPLAY_S = 20  # a hook has 30 s in all: a replay gives up first and says why
SURE_MOVES = re.compile(  # the plain cds a line starts with, among settings that cannot fail: what follows runs where they led
    r"\A\s*(?:(?:cd[ \t]+[^;&|\n()<>{}]*?(?:[ \t]*\d?>{1,2}[ \t]*(?:&\d|[^\s;&|<>]+))*[ \t]*(?:&&|;|\n|\|\|[ \t]*exit\b[^;&|\n]*(?:;|\n|&&))"
    r"|(?:set[ \t]+[-+][^;&|\n()<>]*|(?:export[ \t]+)?\w+=[^\s;&|()<>`]*[ \t]*)(?:&&|;|\n))\s*)*")
RUNS_AGAIN = re.compile(r"(?<![\w$./-])(?:for|while|until|function)(?![\w./-])|\(\s*\)")  # a loop or a function body
MOVES = re.compile(r"(?<![\w./-])(?:cd|pushd|popd)(?![\w./-])")
OPENERS = frozenset({"then", "do", "else", "if", "while", "!"})
NO_REPOSITORY = "its folder is not a repository yet; run git init in its own command first"
STAGE_FIRST = "sdlc: what this commit would hold cannot be told from the line ({}). Stage in its own command first, then commit."
NO_TREE = ("sdlc: the check recorded no tree a commit could hold: a file git is told to overlook (assume-unchanged, skip-worktree) "
           "counts as changed, and so does a nested repository with changes of its own. Undo that, run /sdlc:check, then commit.")
PART = """sdlc: this commit takes only a part of the checked files, a tree nobody tested. Left out: {}. Any one of:
  add them: git add <file>, or git add -A for all
  ignore them: .gitignore
  move them away: to the job's temporary folder (a change to a tracked file: git stash push -u)
Then /sdlc:check if the files changed, and commit."""


class Untold(Exception):
    """The line does not say what the commit would hold."""


class Commit(NamedTuple):
    folder: Path  # where git runs
    staged: tuple[tuple[Path, tuple[str, ...]], ...] = ()  # (folder, arguments) of each `git add` before it
    everything: bool = False  # -a
    include: bool = False  # -i
    paths: tuple[str, ...] = ()
    untold: str = ""  # why the line does not say what goes in
    dry: bool = False  # --dry-run: nothing is recorded


def git_call(words: list[str]) -> tuple[str, list[str], str] | None:
    """(verb, arguments, the -C folder) when these words run git."""
    start = next((i for i, w in enumerate(words) if os.path.basename(w) == "git"), None)
    if start is None:
        return None
    rest, folder = words[start + 1:], ""
    while rest and rest[0].startswith("-"):
        folder = os.path.join(folder, os.path.expanduser(rest[1])) if rest[0] == "-C" and len(rest) > 1 else folder
        rest = rest[2 if rest[0] in ("-C", "-c", "--git-dir", "--work-tree") else 1:]
    return (rest[0], rest[1:], folder) if rest else None


def cluster(word: str) -> tuple[str, bool]:
    """(the flags of one `-xyz` word, whether its value is the next word)."""
    for at, letter in enumerate(word[1:], 1):
        if letter in "uS":  # their value is attached, or there is none
            return word[1:at], False
        if letter in VALUE_LETTERS:
            return word[1:at], not word[at + 1:]
    return word[1:], False


def option(word: str, commit: Commit) -> tuple[Commit, bool]:
    """The commit with this option read, and whether the next word is its value."""
    name = word.split("=", 1)[0]
    flags, valued = ("", word in VALUE_OPTIONS) if word.startswith("--") else cluster(word)
    commit = commit._replace(dry=commit.dry or name == "--dry-run")
    if name in UNTOLD_OPTIONS or "p" in flags:
        commit = commit._replace(untold=f"`git commit {word}` chooses what goes in as it runs")
    everything = commit.everything or "a" in flags or name == "--all"
    include = commit.include or "i" in flags or name == "--include"
    return commit._replace(everything=everything, include=include), valued


def read_commit(args: list[str], commit: Commit) -> Commit:
    rest, paths = list(args), []
    while rest:
        word = rest.pop(0)
        if word == "--":
            paths, rest = paths + rest, []
        elif word.startswith("-") and len(word) > 1:
            commit, valued = option(word, commit)
            rest = rest[1:] if valued else rest
        else:
            paths.append(word)
    return commit._replace(paths=tuple(paths))


def unstageable(verb: str, args: list[str]) -> str:
    """Why this command before a commit hides what goes in; "" when it does not."""
    if verb == "add" and any(a.startswith("-") and a not in ADD_FLAGS for a in args):
        return "`git add` here chooses what goes in as it runs"
    new_branch = verb in ("checkout", "switch") and args[:1] in (["-b"], ["-c"]) and len(args) == 2  # the index stays
    return f"`git {verb}` comes before the commit on the same line" if verb in STAGES and not new_branch else ""


def repository(folder: Path) -> Path:
    """The top of the repository `folder` lies in, however it is spelled; the folder itself where there is none."""
    plain = Path(os.path.realpath(folder))
    return next((above for above in (plain, *plain.parents) if (above / ".git").exists()), plain)


class Line:
    """The line read command by command: the folder it is in, and what was staged where."""

    def __init__(self, cwd: Path) -> None:
        self.folder, self.staged, self.untold, self.commits = cwd, {}, {}, []
        self.lost = self.doubted = False  # the folder is unsure now; it was for some commit

    def read(self, words: list[str]) -> None:
        bare = [w.lstrip("({") for w in words]
        start = next((i for i, w in enumerate(bare) if w and w not in OPENERS), len(bare))
        if bare[start:start + 1] == ["cd"]:
            self.lost = self.lost or start > 0 or bare[start] != words[start]  # in a group or after a keyword
            self.move(words[start + 1:])
        elif call := git_call(words):
            self.git(*call)

    def move(self, to: list[str]) -> None:
        """Follow a cd; one that cannot be read, or has nowhere to go, leaves the folder unsure."""
        if len(to) != 1 or "$" in to[0] or "`" in to[0] or to[0] == "-":
            self.lost = True
            return
        self.folder = self.folder / os.path.expanduser(to[0])
        self.lost = self.lost or not self.folder.is_dir()

    def git(self, verb: str, args: list[str], inner: str) -> None:
        self.lost = self.lost or "$" in inner
        folder = self.folder if "$" in inner else self.folder / inner
        top = repository(folder)
        if verb == "commit":
            before = Commit(folder, tuple(self.staged.get(top, ())), untold=self.untold.get(top, ""))
            self.doubted = self.doubted or self.lost
            self.commits.append(read_commit(args, before))
        elif why := unstageable(verb, args):
            self.untold[top] = why
        elif verb == "add":
            self.staged.setdefault(top, []).append((folder, tuple(args)))


def read_line(command: str, cwd: Path) -> Line:
    text, _ = shellread.without_heredocs(command)
    text = shellread.without_comments(text)
    line, outside, at = Line(cwd), [], 0
    shown = shellread.mask(text)
    sure = SURE_MOVES.match(shown)  # it matches the empty start too
    for segment, masked in shellread.segments(text):
        at = shown.index(masked, at)
        line.lost = line.lost or bool(MOVES.search(masked, max(0, (sure.end() if sure else 0) - at)))
        at += len(masked)
        opened = masked.count("(") - masked.count(")")
        outside += [line.folder] * opened  # a ( ) group gives the folder back when it closes
        line.read(words_of(segment))
        for _ in range(-opened):
            line.folder = outside.pop() if outside else line.folder
    if RUNS_AGAIN.search(shown):  # a cd written after the commit can still run before it
        line.doubted = line.doubted or line.lost
    return line


def commits(command: str, cwd: Path) -> list[Commit]:
    """Every commit the line shows as a command of its own."""
    return read_line(command, cwd).commits


def hidden(command: str) -> bool:
    """A commit may run inside a substitution or another shell, where no folder is read."""
    text, _ = shellread.without_heredocs(command)
    handed = [inner for segment, shown in shellread.segments(text) for inner in shell_strings(segment, shown)]
    return any("commit" in inner for inner in handed + shellread.substitutions(text))


SHELL = re.compile(r"(?:ba|z|da)?sh")
TO_A_FILE = re.compile(  # a whole line that only writes a heredoc, quoted so nothing in it runs, into a file
    r"""(?m)^[ \t]*cat[ \t]*(?:>>?[ \t]*(?P<a>[\w./-]+)[ \t]*<<-?[ \t]*'(?P<ea>\w+)'|<<-?[ \t]*'(?P<eb>\w+)'[ \t]*>>?[ \t]*(?P<b>[\w./-]+))[ \t]*$""")
FED = re.compile(r"""<<-?[ \t]*["']?(\w+)["']?[^\n]*\n(.*?)\n[ \t]*\1(?![\w])""", re.DOTALL)


def without_written(command: str) -> str:
    """The line less each body that is only written to a file which nothing later on the line names."""
    shown, at = shellread.mask(command), 0
    while found := TO_A_FILE.search(command, at):
        at = found.end()
        end = re.compile(rf"(?m)^{found['ea'] or found['eb']}$").search(command, at)
        if end and "<<" in shown[found.start():found.end()] and os.path.basename(found["a"] or found["b"]) not in command[end.end():]:
            command, shown = command[:at] + command[end.end():], shown[:at] + shown[end.end():]
    return command


def handed_on(words: list[str]) -> list[str]:
    """The command strings these words give a shell, wherever in them the shell stands."""
    if words[:1] == ["eval"]:
        return [" ".join(words[1:])]
    found = []
    for at, word in enumerate(words):
        if SHELL.fullmatch(os.path.basename(word)):
            flag = next((i for i in range(at + 1, len(words)) if re.fullmatch(r"-\w*c", words[i])), None)
            found += words[flag + 1:flag + 2] if flag else []
    return found


def handed(command: str) -> list[str]:
    """Every command line this one gives something else to run: a shell's string, what a wrapper, xargs or find starts, and
    what those give on in turn. The gates read each as they read the line itself."""
    text = without_written(command)
    line, _ = shellread.without_heredocs(text)
    found: list[str] = []
    quoted = shellread.quoted_words(line)
    for started, strings in commands(text):
        words = started.words
        program = os.path.basename(words[0]) if words else ""
        inner = [*strings, *handed_on(words)]
        if SHELL.fullmatch(program) and all(w.startswith("-") for w in words[1:]):  # it reads what the line pipes or feeds it
            inner, quoted = [*inner, *quoted], []  # once, however many shells the line has
        for string in inner:
            found += [string, *handed(string)]
        if program in SPAWNS or program in ("git", "gh"):
            at = next((i for i, w in enumerate(words) if os.path.basename(w) in ("git", "gh")), None)
            found += [] if at is None else [shlex.join([os.path.basename(words[at]), *words[at + 1:]])]
    return list(dict.fromkeys(found))


def runs_commit(command: str, written: re.Pattern) -> bool:
    """Whether the line runs a commit: `written` finds one where a command starts, in the line or in what it hands on; quoted
    text is data unless a shell reads it."""
    text = without_written(command)
    line, _ = shellread.without_heredocs(text)
    plain = [line, *(body for _, body in FED.findall(text)), *handed(command)]
    return any(written.search(shellread.mask(one)) for one in plain)


def common_dir(folder: Path) -> str | None:
    """The git folder the repository at `folder` shares with its worktrees; None when there is none to ask."""
    try:
        out = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=folder, capture_output=True, text=True, check=False,
                             timeout=st.TREE_S)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return os.path.realpath(folder / out.stdout.strip()) if out.returncode == 0 else None


def goes_to(commit: Commit, cwd: Path) -> Path:
    """The folder whose record judges this commit: its own repository's, and the session's for a worktree that has none."""
    theirs, mine = common_dir(commit.folder), common_dir(cwd)
    if theirs is None or theirs == mine and not (st.root(str(commit.folder)) / ".sdlc").exists():
        return cwd
    return commit.folder


def judged(command: str, cwd: str | None) -> list[tuple[Path, Commit]]:
    """(folder that judges, commit) for every commit of the line; the session's own too when the line does not show them all,
    or does not say for sure where it goes."""
    here = Path(cwd or ".")
    line = read_line(command, here)
    found = [(goes_to(c, here), c) for c in line.commits]
    found = [(folder, c if common_dir(c.folder) else c._replace(untold=NO_REPOSITORY)) for folder, c in found]
    unsure = line.doubted and not any(repository(c.folder) == repository(here) for _, c in found)
    return found if found and not unsure and not hidden(command) else [*found, (here, Commit(here))]


class Replay:
    """git over a copy of the index and an object folder of its own."""

    def __init__(self, folder: Path, scratch: str, ends: float | None = None) -> None:
        self.ends = time.monotonic() + REPLAY_S if ends is None else ends
        root = st.root(str(folder))
        self.index, objects = (root / st.git(root, "rev-parse", "--git-path", name).strip() for name in ("index", "objects"))
        self.folder, self.scratch = folder, scratch
        self.env = {**os.environ, "GIT_OBJECT_DIRECTORY": f"{scratch}/objects", "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(objects)}
        os.mkdir(self.env["GIT_OBJECT_DIRECTORY"])
        self.fresh("index")

    def fresh(self, name: str) -> None:
        self.env["GIT_INDEX_FILE"] = f"{self.scratch}/{name}"
        if self.index.exists():
            shutil.copy2(self.index, self.env["GIT_INDEX_FILE"])  # its time too, or git would trust a stale entry

    def git(self, *args: str, cwd: Path | None = None) -> str:
        try:
            out = subprocess.run(["git", *args], cwd=cwd or self.folder, env=self.env, capture_output=True, text=True, check=False,
                                 timeout=max(0, self.ends - time.monotonic()))
        except subprocess.TimeoutExpired as late:
            raise Untold(f"`git {args[0]}` takes more than {REPLAY_S} s here") from late
        if out.returncode:
            raise Untold(f"`git {args[0]}` could not be replayed: {out.stderr.strip()[:200]}")
        return out.stdout.strip()

    def tree_of(self, commit: Commit) -> str:
        """The id of the tree the commit would record."""
        for folder, args in commit.staged:
            self.git("add", *args, cwd=folder)
        if commit.everything:
            self.git("add", "-u")
        if commit.paths:
            if not commit.include:  # only these paths, over what HEAD holds
                self.git("read-tree", "HEAD")
            self.git("add", "--", *commit.paths)
        return self.git("write-tree")

    def left_out(self, tree: str) -> list[str]:
        """The files of a commit of everything that `tree` does not hold as they are, sdlc's own aside."""
        self.fresh("all")
        self.git("add", "-A")
        names = self.git("diff-tree", "-r", "--name-only", "--no-renames", "-z", tree, self.git("write-tree")).split("\0")
        return [n for n in names if n and ".sdlc" not in Path(n).parts]


def missing(commit: Commit, checked: str, ends: float | None = None) -> list[str]:
    """The checked files this commit leaves out; none when it records them all, or records nothing new."""
    with tempfile.TemporaryDirectory(prefix="sdlc-part-") as scratch:
        replay = Replay(commit.folder, scratch, ends)
        tree = replay.tree_of(commit)
        if tree == checked or tree == st.git(st.root(str(commit.folder)), "rev-parse", "--verify", "-q", "HEAD^{tree}").strip():
            return []
        return replay.left_out(tree)


def partial(folder: Path, commit: Commit, ends: float | None = None) -> str | None:
    """Why this commit is not of everything the check of `folder` saw; None when it is, or where no check is recorded."""
    root = st.root(str(folder))
    state = st.load(str(root)) if (root / ".sdlc").exists() else {}
    if "checked_hash" not in state:
        return None
    if commit.untold:
        return STAGE_FIRST.format(commit.untold)
    if not state.get("checked_commit_tree"):
        return NO_TREE
    try:
        names = missing(commit, state["checked_commit_tree"], ends)
    except Untold as why:
        return STAGE_FIRST.format(why)
    more = f" and {len(names) - SHOWN} more" if len(names) > SHOWN else ""
    return PART.format(", ".join(names[:SHOWN]) + more) if names else None
