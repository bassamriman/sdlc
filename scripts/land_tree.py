"""The git side of `fleet.py land`: fetch the pull request, build the tree the base would have after the merge, read the base's
definition, and hold that tree in one reused worktree."""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import check_queue
import fleet_deps
import fleet_store
import state as st
from land_holds import Change

REMOTE = re.compile(r"(?:git@github\.com:|(?:https|ssh)://(?:[\w.-]+@)?github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?")
KEPT = ("node_modules", ".venv", "venv")  # installed once in the land worktree; the pack's own folders are added to these
GIT_TIMEOUT_S = 600


class Stop(Exception):
    """An early end of a run, with its exit code."""

    def __init__(self, code: int, why: str) -> None:
        super().__init__(why)
        self.code = code


def ssh_env(repo: Path) -> dict:
    """ssh that never asks for a password, unless the owner chose their own ssh: the variable would override that choice."""
    given = os.environ.get("GIT_SSH_COMMAND")
    if not given:
        chosen = subprocess.run(["git", "-C", str(repo), "config", "--get", "core.sshCommand"], capture_output=True, check=False).stdout
        if chosen or os.environ.get("GIT_SSH"):
            return {}
    return {"GIT_SSH_COMMAND": f"{given or 'ssh'} -oBatchMode=yes"}


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """No hook runs: an earlier pull request's code ran beside this store and must not run again as the orchestrator. Nothing
    asks for a password, and nothing waits for ever: the repository's lock is held meanwhile. A file name need not be UTF-8."""
    quiet = {**os.environ, "GIT_TERMINAL_PROMPT": "0", **ssh_env(repo)}
    try:
        return subprocess.run(["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", *args], capture_output=True, text=True,
                              errors="surrogateescape", check=False, env=quiet, stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise Stop(2, f"git {args[0]} took more than {GIT_TIMEOUT_S} seconds in {repo}: run it again") from None


def must(repo: Path, *args: str) -> str:
    done = git(repo, *args)
    if done.returncode:
        raise Stop(2, f"git {args[0]} failed: {(done.stderr.strip().splitlines() or ['no message'])[-1]}")
    return done.stdout.strip()


def slug_of(remote: str) -> str | None:
    found = REMOTE.fullmatch(remote)
    return found.group(1).lower() if found else None


def source_slug(agent: dict) -> str | None:
    """owner/repo on GitHub; an agent made from a local path is read from that checkout's origin."""
    if agent.get("repo"):
        return slug_of(agent["repo"])
    done = git(Path(agent.get("path", ".")), "config", "--get", "remote.origin.url")
    return slug_of(done.stdout.strip())


def github_remote(store: Path, slug: str) -> str:
    listed = git(store, "config", "--get-regexp", r"^remote\..*\.url$").stdout.splitlines()
    for line in listed:
        key, _, address = line.partition(" ")
        if slug_of(address) == slug:
            return key[len("remote."):-len(".url")]
    raise Stop(2, f"{store} has no remote on github.com/{slug}")


@contextlib.contextmanager
def fetched(store: Path, remote: str, pr: dict):
    """The base branch and the PR head, under refs/land/ for the length of the run."""
    base, number = pr["baseRefName"], int(pr["number"])
    refs = (f"refs/land/{number}/base", f"refs/land/{number}/head")
    if git(store, "check-ref-format", f"refs/heads/{base}").returncode:
        raise Stop(2, f"{base!r} is not a branch name")
    try:
        must(store, "fetch", "-q", "--no-tags", remote, f"+refs/heads/{base}:{refs[0]}", f"+refs/pull/{number}/head:{refs[1]}")
        yield tuple(must(store, "rev-parse", ref) for ref in refs)
    finally:
        for ref in refs:
            with contextlib.suppress(Stop):  # a slow cleanup must not replace the run's answer
                git(store, "update-ref", "-d", ref)


def commit_tree_on_github(store: Path, remote: str, commit: str) -> str:
    """The tree of a commit GitHub holds, by its id: never the base's tip, which other merges move."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise Stop(2, f"gh reports no usable merge commit: {commit!r}")
    must(store, "fetch", "-q", "--no-tags", remote, commit)
    return must(store, "rev-parse", f"{commit}^{{tree}}")


def merged_tree(store: Path, base: str, head: str) -> tuple[str | None, list[str]]:
    """The tree of the merge, or None and the files that conflict."""
    done = git(store, "merge-tree", "--write-tree", "--name-only", "--no-messages", base, head)
    if done.returncode not in (0, 1):
        raise Stop(2, f"git merge-tree failed: {done.stderr.strip()}")
    tree, *files = done.stdout.splitlines()
    return (tree, []) if done.returncode == 0 else (None, [name for name in files if name])


def changes_of(store: Path, base: str, head: str) -> list[Change]:
    """What the pull request itself changes: from the merge base to its head."""
    fork = must(store, "merge-base", base, head)
    words = iter(must(store, "diff", "--name-status", "-M", "-z", fork, head, "--").split("\0"))
    found = []
    for status in words:
        if status:
            paths = tuple(next(words) for _ in range(2 if status[0] in "RC" else 1))
            found.append(Change(status[0], paths))
    return found


def definition_of(store: Path, base: str, name: str) -> tuple[dict, list[str]]:
    """The check definition of the BASE commit, and the steps to run: its `land` list, else its `check` list."""
    shown = git(store, "show", f"{base}:{st.DEFINITION}")
    if shown.returncode:
        raise Stop(3, f"no tracked definition on {name}: only the owner can add one")
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, st.DEFINITION).write_text(shown.stdout)
        stack = st.definition(Path(folder))
    if isinstance(stack, str):
        raise Stop(2, f"on {name}: {stack}")
    steps = stack["land"] if "land" in stack else stack.get("check", [])  # state.definition has validated `land`
    if not steps or not all(isinstance(s, str) for s in steps):
        raise Stop(2, f"on {name}: {st.DEFINITION} has no list of steps to run")
    return stack, steps


@contextlib.contextmanager
def one_at_a_time(folder: Path, arrived: int | None = None):
    """Two runs never share the worktree; they take it in the order they came, and a run that waits says so. Yields the
    seconds it waited."""
    folder.parent.mkdir(parents=True, exist_ok=True)
    lock, places = folder.with_name(folder.name + ".lock"), folder.with_name(folder.name + ".turn")
    places.mkdir(exist_ok=True)

    def held() -> list[str]:
        return [f"WAIT: another land of this repository is running (pid {check_queue.read_holder(lock).get('pid', 'unknown')})"]

    began = time.monotonic()
    with check_queue.take_turn(check_queue.Line(places, [lock], held), check_queue.Turn("land", arrived)) as handle:
        handle.truncate(0)
        handle.write(json.dumps({"pid": os.getpid()}))
        handle.flush()
        yield time.monotonic() - began


@contextlib.contextmanager
def slot(stack: dict, arrived: int | None = None):
    """One of the fleet's check slots for these steps; the caller's environment is left as it was."""
    import check  # lazy: check imports fleet, which imports this module

    nested = check.HELD in os.environ
    try:
        with check.check_slot(stack, check_queue.Turn("land", arrived)):
            yield
    finally:
        if not nested:
            os.environ.pop(check.HELD, None)  # the slot leaves it behind, and this caller goes on


@contextlib.contextmanager
def scrubbed():
    """The steps run the PR's own code: it gets none of the orchestrator's identity and a telemetry folder of its own."""
    saved = {k: v for k, v in os.environ.items() if k.startswith("SDLC_")}
    data = tempfile.mkdtemp(prefix="sdlc-land-")
    try:
        for key in saved:
            del os.environ[key]
        os.environ["SDLC_DATA_DIR"] = data
        yield
    finally:
        for key in [k for k in os.environ if k.startswith("SDLC_")]:
            del os.environ[key]
        os.environ.update(saved)
        shutil.rmtree(data, ignore_errors=True)


def forget_tracked(tree: Path) -> None:
    """The last run's tracked files go first: one under a kept dependency folder would otherwise outlive its pull request."""
    top = tree.resolve()
    for name in git(tree, "ls-tree", "-r", "-z", "--name-only", "HEAD").stdout.split("\0"):
        target = tree / name
        if name and (target.is_symlink() or target.is_file()) and target.parent.resolve().is_relative_to(top):
            target.unlink()


def drop_foreign(store: Path, tree: Path) -> None:
    """A worktree whose store is gone, or of another repository of the same name, is not reused."""
    if not (tree / ".git").is_file():
        return
    common = git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    if not common:
        shutil.rmtree(tree)
    elif Path(common).resolve() != (store / ".git").resolve():
        fleet_store.remove_workspace(tree)


def reuse(store: Path, tree: Path, commit: str) -> None:
    """The one worktree of this repository, reset to the commit, whatever state the last run left it in."""
    drop_foreign(store, tree)
    if not (tree / ".git").is_file():
        shutil.rmtree(tree, ignore_errors=True)
        git(store, "worktree", "prune")  # after the removal, so the store forgets a folder it still listed
        must(store, "worktree", "add", "-q", "--detach", str(tree), commit)
    gitdir = Path(must(tree, "rev-parse", "--absolute-git-dir"))
    forget_tracked(tree)
    for name in ("index", "index.lock", "HEAD.lock"):  # a killed run leaves a lock, and a step may have rewritten the index
        (gitdir / name).unlink(missing_ok=True)
    must(tree, "reset", "-q", "--hard", commit)


def clean(fleet: dict, tree: Path) -> None:
    """Nothing of the last run stays but the installed dependencies."""
    kept = {*KEPT, *(Path(spec["dir"]).name for spec in fleet_deps.specs_for(fleet, tree))}
    must(tree, "clean", "-q", "-ffdx", *(flag for name in sorted(kept) for flag in ("-e", name)))


def note_base(tree: Path, base: str) -> None:
    """perf.gate compares front-end files with this commit. The PR's tree could hold a link here: it is replaced, never followed."""
    folder = tree / ".sdlc"
    if folder.is_symlink() or folder.is_file():
        folder.unlink()
    elif folder.exists():
        shutil.rmtree(folder)
    st.save({"base_sha": base}, str(tree))
