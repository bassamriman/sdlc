"""Fleet storage: one git store per source repository under <root>/.sdlc/repos, and a linked worktree of it per agent, so
history is stored once. A worktree that cannot be added (or fleet.json "workspace": "clone") is a clone that borrows the
store's objects. The store never has a branch checked out, and never carries .claude/settings.local.json: Claude Code reads
the main repository's local settings for every worktree, so one there would override each agent's own."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import trust
from fleet_core import repo_dir


def run_git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def git_try(repo: Path, *args: str) -> tuple[bool, str, str]:
    """(whether git succeeded, its output, the first line of its error); no answer in 60 seconds is a failure."""
    try:
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, "", str(e).splitlines()[0]
    error = done.stderr.strip().splitlines()
    return done.returncode == 0, done.stdout.strip(), error[0] if error else f"git exited {done.returncode}"


def git_out(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True).stdout.strip()


def landed_on(repo: Path, branch: str, base: str) -> bool:
    """True only when the branch's work is provably on the remote base: every commit has a patch-equal commit there (rebase
    merge), or each file the branch changed is byte-identical on the base (squash merge). Anything unproven is not landed."""
    if not git_out(repo, "rev-parse", "--verify", "-q", base):
        return False
    answered, cherry, _ = git_try(repo, "cherry", base, branch)
    if not answered:
        return False
    if not any(line.startswith("+") for line in cherry.splitlines()):
        return True
    point = git_out(repo, "merge-base", base, branch)
    listed = git_out(repo, "-c", "core.quotePath=false", "diff", "-z", "--no-renames", "--name-only", point, branch) if point else ""
    files = [f for f in listed.split("\0") if f]  # NUL-separated and unquoted, so every changed path (renames included) is a real pathspec
    return bool(files) and subprocess.run(["git", "-C", str(repo), "--literal-pathspecs", "diff", "--quiet", base, branch, "--", *files]).returncode == 0


def at_risk(repo: Path, base: str | None) -> tuple[list[str], list[str], list[str]]:
    """(why git could not answer, stashes, uncommitted files and commits on no remote branch). After one question goes
    unanswered no more are asked: the answer is already "keep"."""
    unknown: list[str] = []

    def ask(*args: str) -> list[str]:
        if unknown:
            return []
        answered, out, error = git_try(repo, *args)
        if not answered:
            unknown.append(f"git could not answer in {repo}: {error}")
        return out.splitlines() if answered else []

    top = ask("rev-parse", "--show-toplevel")
    if top and not os.path.samefile(top[0], repo):  # a folder that lost its .git is answered by the repository around it
        unknown.append(f"git could not answer in {repo}: it answers for {top[0]}")
    lost, stashes = ask("status", "--porcelain"), []
    if is_worktree(repo):  # the store's other branches are other agents' work, and they stay in the store either way
        branches = ["HEAD"]
    else:
        branches = ask("for-each-ref", "--format=%(refname:short)", "refs/heads")
        stashes = ask("stash", "list")  # it goes with a full clone; a worktree's stash is the store's and outlives the folder
    for branch in branches:
        commits = ask("log", "--oneline", branch, "--not", "--remotes")
        if commits and not (base and landed_on(repo, branch, f"origin/{base}")):
            lost += commits
    return unknown, stashes, lost


def unpushed(repo: Path, base: str | None = None) -> list[str]:
    """Local commits or changes that would be lost with the clone: uncommitted files, stashes and commits on no remote branch,
    minus branches whose work already landed on origin/<base> through a squash or rebase merge. A git that cannot answer
    counts as work."""
    unknown, stashes, lost = at_risk(repo, base)
    return list(dict.fromkeys([*unknown, *stashes, *lost]))


def fetched(repo: Path, base: str) -> bool:
    try:
        return subprocess.run(["git", "fetch", "-q", "origin", "--", base], cwd=repo, capture_output=True, timeout=30, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def contains_base(repo: Path, base: str, *, fetch: bool = True) -> bool:
    """False only when the clone, with a fresh origin ref, lacks the base tip: unknown must not produce a "rebase" order."""
    if fetch and not fetched(repo, base):
        return True
    try:
        return subprocess.run(["git", "merge-base", "--is-ancestor", f"origin/{base}", "HEAD"], cwd=repo, capture_output=True, timeout=30, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return True


def add_publish_remote(source: str, repo: Path) -> None:
    """A clone of a local checkout has that checkout as origin; give it the checkout's own remote too, named for where it points."""
    url = subprocess.run(["git", "-C", source, "remote", "get-url", "origin"], capture_output=True, text=True)
    target = url.stdout.strip()
    if target and "://" not in target and not re.match(r"^[\w.-]+@[\w.-]+:", target) and not target.startswith("/"):
        target = str((Path(source) / target).resolve())  # a relative origin means relative to the checkout, not to the clone
    if url.returncode == 0 and target and target != str(Path(source).resolve()):
        subprocess.run(["git", "-C", str(repo), "remote", "add", "github" if "github.com" in target else "upstream", target], capture_output=True)


def source_of(agent: dict) -> str:
    return agent.get("repo") or agent.get("path")


def store_dir(root: Path, agent: dict) -> Path:
    source = source_of(agent).rstrip("/")
    name = Path(source).name.removesuffix(".git")
    return root / ".sdlc" / "repos" / f"{name}-{hashlib.sha1(source.encode()).hexdigest()[:8]}"


def is_worktree(repo: Path) -> bool:
    return (repo / ".git").is_file()


def ensure_store(root: Path, agent: dict) -> Path:
    """The fleet's one copy of this source, fetched; created on first use with its HEAD detached so every branch is free."""
    store, source = store_dir(root, agent), source_of(agent)
    if store.exists():
        git_try(store, "fetch", "-q", "origin")  # a time limit: a reset asks this while it holds the fleet's step
        return store
    store.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "--quiet", "--no-checkout", source, str(store)], check=True)
    head = run_git(store, "rev-parse", "--verify", "-q", "HEAD").stdout.strip()
    if head:
        local = run_git(store, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip()
        run_git(store, "update-ref", "--no-deref", "HEAD", head)
        if local:
            run_git(store, "branch", "-D", local)
    run_git(store, "config", "gc.pruneExpire", "never")  # reference clones borrow these objects
    if agent.get("path") and not agent.get("repo"):
        add_publish_remote(source, store)
    trust.created(root, store)
    return store


def add_worktree(store: Path, repo: Path, branch: str, base: str) -> bool:
    run_git(store, "worktree", "prune")  # a folder deleted by hand must not keep its branch taken
    if run_git(store, "rev-parse", "--verify", "-q", f"refs/heads/{branch}").returncode == 0:
        return run_git(store, "worktree", "add", "-q", str(repo), branch).returncode == 0
    start = f"origin/{base}" if run_git(store, "rev-parse", "--verify", "-q", f"origin/{base}").returncode == 0 else "HEAD"
    return run_git(store, "worktree", "add", "-q", "--no-track", "-b", branch, str(repo), start).returncode == 0


def reference_clone(store: Path, repo: Path, agent: dict, base: str) -> None:
    source = source_of(agent)
    subprocess.run(["git", "clone", "--quiet", "--reference", str(store), source, str(repo)], check=True)
    if agent.get("path") and not agent.get("repo"):
        add_publish_remote(source, repo)
    if run_git(repo, "switch", "-c", agent["branch"], f"origin/{base}").returncode != 0:
        run_git(repo, "switch", "-c", agent["branch"])


def clone(root: Path, agent: dict, base: str, mode: str = "worktree") -> str:
    repo = repo_dir(root, agent)
    if repo.exists():
        return "exists"
    store = ensure_store(root, agent)
    if mode == "clone" or not add_worktree(store, repo, agent["branch"], base):
        shutil.rmtree(repo, ignore_errors=True)  # only what the failed add left: the folder did not exist above
        reference_clone(store, repo, agent, base)
    for folder in (repo, store):  # a reference clone does not share its store's trust
        trust.created(root, folder)
    return "cloned"


def trust_folder(repo: Path) -> Path:
    """The folder the owner trusts for this workspace: a worktree shares its store's trust."""
    if not is_worktree(repo):
        return repo
    common = run_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    return Path(common).parent if common else repo


def failure(command: list, seconds: float) -> str | None:
    """Why a command did not succeed within `seconds`; None when it did."""
    try:
        done = subprocess.run(command, capture_output=True, text=True, check=False, timeout=seconds)
    except (OSError, subprocess.TimeoutExpired) as e:
        return str(e)
    return None if done.returncode == 0 else ((done.stderr or "").strip().splitlines() or [f"exit {done.returncode}"])[0]


class NotRemoved(Exception):
    """A workspace that was left as it is; the message says why."""


def remove_workspace(repo: Path) -> None:
    """Remove an agent's workspace folder; a worktree is removed by its store, and its branch stays there. A worktree whose
    store cannot be found or whose removal git refuses raises NotRemoved: nothing else ever deletes its tree."""
    if is_worktree(repo):
        answered, common, error = git_try(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if not answered or not common:
            raise NotRemoved(f"its store cannot be found: {error}")
        store = Path(common).parent
        done = run_git(store, "worktree", "remove", "--force", str(repo))  # no time limit: a cut removal leaves half a tree
        if done.returncode != 0:
            why = f"git refused to remove the worktree: {(done.stderr.strip().splitlines() or ['no reason'])[0]}"
            if run_git(repo, "rev-parse", "--git-dir").returncode != 0:
                why += "; it is partly removed and no longer registered, so look at it and remove it by hand"
            raise NotRemoved(why)
        run_git(store, "worktree", "prune")
        return
    if repo.exists():  # only the workspace itself: its parent holds the agent's outbox and brief
        shutil.rmtree(repo)


class NotSaved(Exception):
    """A workspace's work could not be put on a backup branch; the message says why."""


def refuse_locked(repo: Path) -> None:
    """NotSaved while the index is held: a later switch would fail after the session and its state are gone."""
    answered, path, error = git_try(repo, "rev-parse", "--path-format=absolute", "--git-path", "index.lock")
    if not answered:
        raise NotSaved(error)
    if Path(path).exists():
        raise NotSaved("index.lock exists: another git process, or one that was stopped, holds the index")


def refuse_unheld(repo: Path, branch: str, holder: str) -> None:
    """NotSaved when `branch` exists and has commits that neither `holder` nor a remote holds, or git cannot say."""
    if run_git(repo, "rev-parse", "-q", "--verify", f"refs/heads/{branch}").returncode != 0:
        return
    answered, commits, error = git_try(repo, "log", "--oneline", f"refs/heads/{branch}", "--not", holder, "--remotes")
    if not answered:
        raise NotSaved(error)
    if commits:
        raise NotSaved(f"{branch} has commits the backup would not hold; push or merge it first")


def save_branch(repo: Path, branch: str, message: str, also: str) -> None:
    """Put HEAD and the working tree (but .sdlc) on a new local branch, then point HEAD at it. It is built with a throwaway
    index, so a failure leaves HEAD, the index and the existing branches as they were. NotSaved also when the branch `also`
    has commits that neither the new branch nor a remote holds."""

    def ask(*args: str, index: str | None = None) -> str:
        env = {**os.environ, "GIT_INDEX_FILE": index} if index else None
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env, check=False)
        if done.returncode != 0:
            raise NotSaved((done.stderr.strip().splitlines() or [f"git {args[0]} failed"])[0])
        return done.stdout.strip()

    head = ask("rev-parse", "--verify", "HEAD")
    was_on = run_git(repo, "symbolic-ref", "-q", "HEAD").stdout.strip()
    with tempfile.TemporaryDirectory() as scratch:
        index, mine = f"{scratch}/index", Path(ask("rev-parse", "--path-format=absolute", "--git-path", "index"))
        if mine.is_file():
            shutil.copy2(mine, index)
        ask("add", "-A", index=index)
        ask("reset", "-q", head, "--", ".sdlc", index=index)  # .sdlc stays as HEAD has it
        tree = ask("write-tree", index=index)
    merging = run_git(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD").stdout.strip()
    parents = ["-p", head, *(["-p", merging] if merging else [])]
    same = tree == ask("rev-parse", f"{head}^{{tree}}") and not merging
    commit = head if same else ask("commit-tree", tree, *parents, "-m", message)
    refuse_unheld(repo, also, commit)
    ask("update-ref", f"refs/heads/{branch}", commit, "")
    if ask("rev-parse", "--verify", f"refs/heads/{branch}") != commit:
        raise NotSaved(f"{branch} does not hold the backup")
    ask("symbolic-ref", "HEAD", f"refs/heads/{branch}")
    try:
        ask("reset", "-q")
    except NotSaved:
        run_git(repo, *(["symbolic-ref", "HEAD", was_on] if was_on else ["update-ref", "--no-deref", "HEAD", head]))
        raise
