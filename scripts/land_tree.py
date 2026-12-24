"""The git side of `fleet.py land`: fetch the pull request, build the tree the base would have after the merge, read the base's
definition, and hold that tree in one reused worktree."""
from __future__ import annotations

import contextlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import fleet_deps
import fleet_store
import state as st
from land_holds import Change

REMOTE = re.compile(r"(?:git@github\.com:|(?:https|ssh)://(?:[\w.-]+@)?github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?")
KEPT = ("node_modules", ".venv", "venv")  # installed once in the land worktree; the pack's own folders are added to these


class Stop(Exception):
    """An early end of a run, with its exit code."""

    def __init__(self, code: int, why: str) -> None:
        super().__init__(why)
        self.code = code


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """No hook runs: an earlier pull request's code ran beside this store and must not run again as the orchestrator."""
    return subprocess.run(["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", *args], capture_output=True, text=True, check=False)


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
    steps = stack.get("land", stack.get("check", []))
    if not steps or not isinstance(steps, list) or not all(isinstance(s, str) for s in steps):
        raise Stop(2, f"on {name}: {st.DEFINITION} has no list of steps to run")
    return stack, steps


def reuse(store: Path, tree: Path, commit: str) -> None:
    """The one worktree of this repository, reset to the commit."""
    git(store, "worktree", "prune")
    common = git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip() if (tree / ".git").is_file() else ""
    if common and Path(common).resolve() != (store / ".git").resolve():
        fleet_store.remove_workspace(tree)  # another repository of the same name
    if not (tree / ".git").is_file():
        shutil.rmtree(tree, ignore_errors=True)
        must(store, "worktree", "add", "-q", "--detach", str(tree), commit)
    Path(must(tree, "rev-parse", "--path-format=absolute", "--git-path", "index")).unlink(missing_ok=True)  # a step may have rewritten it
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
