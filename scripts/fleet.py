#!/usr/bin/env python3
"""Multi-repo fleet: one workspace and one named Claude session per agent. Waves come from the dependency graph plus
each workspace's saved context; status is computed, never messaged. CLI: init <fleet.json> [--root <dir>] | status | waves |
launch <agent|orchestrator> [--run] | up [--run] | fanout <text> [--run] | wake <agent> [text] [--run] | pause <agent> | resume <agent> | agents | view [--run] | prune [--done] [--run] | orchestrate [--run] [--wait <seconds>]."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import traceback
import uuid
from pathlib import Path

import bus
import gates

STARTED = {"in-progress", "blocked", "pr-open", "done"}
EXISTS = {"pr-open", "done"}
RUNNING = {"in-progress", "blocked", "pr-open"}


def _load(path: Path, default):
    """A cache file that is missing or corrupt reads as empty; the next write repairs it."""
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _store(path: Path, value) -> None:
    """Write a cache atomically, so a crash mid-write never leaves a half file."""
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2))
    os.replace(tmp, path)


def find_root(start: Path) -> Path | None:
    return next((p for p in (start, *start.parents) if (p / ".sdlc" / "fleet.json").exists()), None)


def load_fleet(root: Path) -> dict:
    return json.loads((root / ".sdlc" / "fleet.json").read_text())


def repo_dir(root: Path, agent: dict) -> Path:
    source = agent.get("repo") or agent.get("path", "")
    return root / agent["name"] / Path(source.rstrip("/")).name.removesuffix(".git")


def read_status(root: Path, agent: dict) -> dict:
    repo = repo_dir(root, agent)
    sdlc = repo / ".sdlc"
    status, pr = "not-started", None
    if (sdlc / "context.md").exists():
        line = next((l for l in (sdlc / "context.md").read_text().splitlines() if l.startswith("**Status**")), "")
        status = line.split(":", 1)[-1].strip() or "in-progress"
    if (sdlc / "state.json").exists():
        pr = json.loads((sdlc / "state.json").read_text()).get("pr_url")
    hooked = bool(pr)  # only the gh pr create hook writes state.json pr_url; a URL mentioned in context.md proves nothing
    if not pr and (sdlc / "context.md").exists():
        found = PR_URL.search((sdlc / "context.md").read_text())
        pr = found.group(0) if found else None
    if hooked and status in ("in-progress", "not-started") and not _merged_marker(sdlc, pr):
        status = "pr-open"  # the prlink hook wrote the PR; the agent's own save may lag behind it
    if status == "pr-open" and repo.exists() and merged_on_github(repo, agent, pr):
        status = "done"  # merged on GitHub without /sdlc:pr done: GitHub is the truth, the saved line is stale
    if hooked and status == "done" and repo.exists() and pr_is_open(repo, pr):
        status = "pr-open"  # a follow-up PR was opened after done; the epic is not finished while it is open
    return {"name": agent["name"], "status": status if repo.exists() else "no-workspace", "pr": pr, "path": str(repo)}


def _merged_marker(sdlc: Path, pr: str) -> bool:
    """This PR is already recorded as merged: a stale pr_url from earlier work must not lift a working agent to pr-open."""
    marker = sdlc / "merged"
    return marker.exists() and marker.read_text().strip() == pr


PR_URL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")


def merged_on_github(repo: Path, agent: dict, pr: str | None) -> bool:
    """The agent's PR is merged: by its URL when known; else a merged PR on the agent's branch whose head contains this
    clone's HEAD, so a branch name reused after a reset never inherits an old PR. A positive answer is cached, since a
    merge is permanent, to keep status calls off the network."""
    cache = repo / ".sdlc" / "merged"
    if cache.exists() and cache.read_text().strip() == (pr or agent.get("branch", "")):
        return True  # a merge is permanent, but only for the PR it was recorded for: a follow-up PR is checked afresh
    merged = pr_merged_by_url(repo, pr) if pr else pr_merged_by_branch(repo, agent.get("branch", ""))
    if merged and cache.parent.exists():
        cache.write_text(pr or agent.get("branch", ""))
    return merged


def gh_out(repo: Path, *args: str) -> str:
    try:
        return subprocess.run(["gh", *args], cwd=repo, capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def pr_is_open(repo: Path, pr: str) -> bool:
    """OPEN only: a closed or merged PR, or a gh failure, leaves the agent's saved status alone."""
    return gh_out(repo, "pr", "view", pr, "--json", "state", "-q", ".state") == "OPEN"


def pr_merged_by_url(repo: Path, pr: str) -> bool:
    return gh_out(repo, "pr", "view", pr, "--json", "state", "-q", ".state") == "MERGED"


def pr_merged_by_branch(repo: Path, branch: str) -> bool:
    heads = gh_out(repo, "pr", "list", "--head", branch, "--state", "merged", "--json", "headRefOid", "-q", ".[].headRefOid").split()
    contains = lambda oid: subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", "HEAD", oid], capture_output=True).returncode == 0
    return any(contains(oid) for oid in heads)


def deps(agent: dict, phase: str) -> list[str]:
    return [d["on"] for d in agent.get("depends", []) if d.get("phase", "start") == phase]


def classify(agent: dict, status: dict) -> tuple[str, object]:
    """The wave bucket an agent falls in and the payload recorded there."""
    name, current = agent["name"], status[agent["name"]]["status"]
    if current == "done":
        return "done", name
    if current in RUNNING:
        waits = [d for d in deps(agent, "merge") if status[d]["status"] != "done"]
        return "running", {"name": name, "status": current, "pr": status[name]["pr"], "cannot_land_until": waits}
    blockers = [d for d in deps(agent, "start") if status[d]["status"] not in EXISTS]
    return ("blocked", (name, blockers)) if blockers else ("ready", name)


def waves(root: Path) -> dict:
    fleet = load_fleet(root)
    status = {a["name"]: read_status(root, a) for a in fleet["agents"]}
    out = {"epic": fleet["name"], "ready": [], "blocked": {}, "running": [], "done": [], "held": sorted(held(root))}
    for agent in fleet["agents"]:
        bucket, payload = classify(agent, status)
        if bucket == "blocked":
            out["blocked"][payload[0]] = payload[1]
        else:
            out[bucket].append(payload)
    return out


def sessions_file(root: Path) -> Path:
    return root / bus.ORCHESTRATOR / "sessions.json"


def listed_sessions() -> list[dict]:
    try:
        out = subprocess.run(["claude", "agents", "--json", "--all"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):  # no claude on PATH, or it hangs
        return []
    return json.loads(out.stdout) if out.returncode == 0 and out.stdout.strip() else []


def session_name(root: Path, name: str) -> str:
    return f"sdlc/{load_fleet(root)['name']}/{name}"


def session_id(root: Path, name: str, listing: list[dict] | None = None) -> str | None:
    """The real session id, found by session name (claude --bg assigns ids itself) and cached in orchestrator/sessions.json."""
    path = sessions_file(root)
    ids = _load(path, {})
    listing = listed_sessions() if listing is None else listing
    wanted = session_name(root, name)
    rows = [r for r in listing if r.get("name") == wanted and r.get("sessionId")]
    if not rows:
        return ids.get(name)  # the cache only stands in when claude cannot be listed
    newest = max(rows, key=lambda r: r.get("startedAt", 0))["sessionId"]  # a relaunch supersedes an older session of the same name
    if ids.get(name) != newest:
        ids[name] = newest
        _store(path, ids)
    return newest


def alive(row: dict) -> bool:
    """A listed session may be finished yet still have a live process; resuming it then forks a copy."""
    pid = row.get("pid")
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def row_of(listing: list[dict], sid: str | None) -> dict | None:
    return next((r for r in listing if sid and r.get("sessionId") == sid), None)


def session_row(root: Path, name: str) -> dict | None:
    listing = listed_sessions()
    return row_of(listing, session_id(root, name, listing))


STUCK_SECONDS = 600
WAKEABLE = ("idle", "stopped")  # broadcasts and the orchestrator nudge never cut off a long silent tool run
RECOVERABLE = WAKEABLE + ("stuck",)  # a targeted wake may stop and resume a stuck session


def jobs_dir() -> Path:
    return Path(os.environ.get("SDLC_JOBS_DIR") or Path.home() / ".claude" / "jobs")


def quiet_seconds(row: dict) -> float | None:
    """Seconds since the session's job record last changed; None when it has no record (then nothing proves it stuck)."""
    key = row.get("id") or str(row.get("sessionId") or "")[:8]
    if not key:
        return None
    record = jobs_dir() / str(key)
    try:
        return time.time() - max(f.stat().st_mtime for f in record.iterdir() if f.is_file())
    except (OSError, ValueError):
        return None


def session_state(root: Path, name: str, listing: list[dict] | None = None) -> str:
    """busy | stuck (listed busy, no new output for `stuck_seconds`) | idle (finished, process alive) | stopped (no process, or unlisted but resumable by cached id) | absent (never started)."""
    listing = listed_sessions() if listing is None else listing
    sid = session_id(root, name, listing)
    row = row_of(listing, sid)
    if row is None:
        return "stopped" if sid else "absent"  # agent view may drop a finished session; its conversation still resumes
    if row.get("status") == "busy":  # `state` is the session's own last label (working, done, blocked), not liveness
        quiet = quiet_seconds(row)
        limit = load_fleet(root).get("stuck_seconds", STUCK_SECONDS)
        return "stuck" if quiet is not None and quiet > limit else "busy"
    return "idle" if alive(row) else "stopped"


def stop_and_wait(root: Path, name: str, seconds: float = 20) -> bool:
    """Stop the session's process and wait until it is gone, so a resume continues the same session instead of forking a copy."""
    sid = session_id(root, name)
    subprocess.run(["claude", "stop", sid[:8]], capture_output=True)  # the CLI takes the short id; the full uuid is silently ignored
    deadline = time.time() + seconds
    while time.time() < deadline:
        row = session_row(root, name)
        if row is None or not alive(row):
            return True
        time.sleep(1)
    return False


def session_cwd(root: Path, name: str, sid: str) -> Path:
    """Where the session runs: its listed cwd, else the agent's clone or the orchestrator workspace. Trust is per folder, so this matters."""
    listed = next((r.get("cwd") for r in listed_sessions() if r.get("sessionId") == sid and r.get("cwd")), None)
    if listed:
        return Path(listed)
    agent = next((a for a in load_fleet(root)["agents"] if a["name"] == name), None)
    return repo_dir(root, agent) if agent else root / bus.ORCHESTRATOR


def session_flags(root: Path, name: str, fleet: dict) -> str:
    """The options a session is launched with: its fleet name, the plugin, the shared resources, model, effort and mode."""
    agent = next((a for a in fleet["agents"] if a["name"] == name), None)
    plugin = f" --plugin-dir {shlex.quote(fleet['plugin_dir'])}" if fleet.get("plugin_dir") else ""
    return f" --name {shlex.quote(session_name(root, name))}{plugin}{shared_flag(root)}{model_flags(fleet, agent)}"


def lacks_job_record(listing: list[dict], sid: str) -> bool:
    """The session was removed from the agent view (its conversation remains). An empty listing proves nothing: claude may have failed."""
    return bool(listing) and row_of(listing, sid) is None


def wake_command(root: Path, name: str, text: str) -> str | None:
    """Re-enter the agent's own session in the background with a new prompt, from its own (trusted) directory."""
    listing = listed_sessions()
    sid = session_id(root, name, listing)
    if not sid:
        return None
    fleet = load_fleet(root)
    agent = next((a for a in fleet["agents"] if a["name"] == name), None)
    env = " ".join(f"{k}={shlex.quote(v)}" for k, v in (agent_env(root, agent, fleet) if agent else {}).items())  # pinned settings back this up
    prefix = f"{env} " if env else ""
    # a listed session keeps its saved options and any flag forks a copy; one without a job record has none saved, and resumes under its own id with them
    flags = session_flags(root, name, fleet) if lacks_job_record(listing, sid) else ""
    return f"cd {shlex.quote(str(session_cwd(root, name, sid)))} && {prefix}claude --resume {sid} --bg{flags} {shlex.quote(text)}"


def wake_now(root: Path, name: str, text: str) -> bool:
    """The reliable wake: never a held agent, never while busy; stop and wait for the process to die; then resume under the same id."""
    if name in held(root):
        return False
    state = session_state(root, name)
    command = wake_command(root, name, text)
    if state in ("busy", "absent") or not command:
        return False
    if state in ("idle", "stuck") and not stop_and_wait(root, name):
        return False
    out = subprocess.run(command, shell=True, capture_output=True, text=True)
    copy = re.search(r"started a copy as ([0-9a-f]+)", out.stderr + out.stdout)
    if copy:  # the original was still alive after all: discard the fork, keep the identity clean
        subprocess.run(["claude", "stop", copy.group(1)], capture_output=True)
        subprocess.run(["claude", "rm", copy.group(1)], capture_output=True)
        return False
    return out.returncode == 0


def is_duplicate(root: Path, agent: str, sid: str) -> bool:
    """Another session under this agent's fleet name while its real one is known; an unknown real id (empty or partial
    lookup) means nothing of it is pruned, and the orchestrator is never pruned."""
    known = session_id(root, agent)
    return known is not None and sid != known and agent != bus.ORCHESTRATOR


def prune_victims(root: Path, *, finished: bool) -> list[str]:
    """Only the fleet's own leftovers: an idle session carrying a fleet session name (sdlc/<epic>/<agent>) that is not that
    agent's recorded session; with finished, also done agents' real sessions. A session the human opened (any other name),
    or anything busy, is never touched."""
    names = [a["name"] for a in load_fleet(root)["agents"]] + [bus.ORCHESTRATOR]
    titles = {session_name(root, n): n for n in names}
    owner = {sid: n for n in names for sid in [session_id(root, n)] if sid}  # resolve by name first, so an empty cache never marks live sessions stray
    done = set(waves(root)["done"])
    victims = []
    for row in listed_sessions():
        sid, title = row.get("sessionId"), row.get("name", "")
        if not sid or title not in titles or row.get("status") in ("busy", "waiting"):  # a session waiting on a human may have one attached
            continue
        if is_duplicate(root, titles[title], sid) or (finished and owner.get(sid) in done):
            victims.append(row.get("id") or sid[:8])
    return victims


CLEAN_DEFAULT = ["node_modules", "dist", "build", "test-results", "playwright-report", ".pytest_cache", ".ruff_cache", ".mypy_cache", "__pycache__", ".next", ".turbo", ".cache", "coverage"]


def clean_names(root: Path) -> list[str]:
    """The directory names a retired clone loses: fleet.json "clean" when it is a list, else CLEAN_DEFAULT."""
    value = _load(root / ".sdlc" / "fleet.json", {}).get("clean")
    return value if isinstance(value, list) and all(isinstance(v, str) for v in value) else CLEAN_DEFAULT


def tree_bytes(path: Path) -> int:
    total = 0
    for f in [path, *path.rglob("*")]:
        try:
            total += 0 if f.is_dir() and not f.is_symlink() else f.lstat().st_size
        except OSError:
            continue
    return total


def holds_work(repo: Path, path: Path) -> bool:
    """True when the directory has tracked files or untracked files git does not ignore (real work), or when git cannot say."""
    rel = str(path.relative_to(repo))
    for extra in ((), ("--others", "--exclude-standard")):
        done = subprocess.run(["git", "-C", str(repo), "ls-files", *extra, "--", rel], capture_output=True, text=True)
        if done.returncode != 0 or done.stdout.strip():
            return True
    return False


def leftovers(repo: Path, names: list[str]) -> list[Path]:
    """Directories named in the list that hold only ignored files, outermost only. Skipped: .git, nested repos and submodules (a
    .git entry inside), symlinks, and any directory with tracked or unignored files, which is work, not a leftover."""
    found, stack = [], [repo]
    while stack:
        try:
            children = sorted(stack.pop().iterdir())
        except OSError:
            continue
        for child in children:
            if child.is_symlink() or not child.is_dir() or child.name == ".git" or (child / ".git").exists():
                continue
            if child.name in names and not holds_work(repo, child):
                found.append(child)
            else:
                stack.append(child)
    return found


def human(size: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{size} B"
        size /= 1024
    return ""


def clean_clone(repo: Path, names: list[str], *, run: bool) -> dict:
    """Delete (or with run=False only count) a clone's rebuildable leftovers; commits and branches are never touched."""
    found = leftovers(repo, names) if repo.exists() else []
    size = sum(tree_bytes(p) for p in found)
    if run:
        for path in found:
            shutil.rmtree(path, ignore_errors=True)
    return {"freed_bytes": size, "freed": human(size), "removed": [str(p.relative_to(repo)) for p in found]}


def clean_retired(root: Path, *, run: bool) -> list[dict]:
    gone = retired(root)
    agents = [a for a in load_fleet(root)["agents"] if a["name"] in gone]
    rows = [{"agent": a["name"], **clean_clone(repo_dir(root, a), clean_names(root), run=run)} for a in agents]
    return [r for r in rows if r["removed"]]


def prune(root: Path, *, finished: bool, run: bool) -> dict:
    """Remove stray copies under the fleet root (sessions that are not the recorded real ones); with finished=True also the real
    sessions of done agents. Also empties the rebuildable leftovers of retired agents' clones, and reports the space freed."""
    victims = prune_victims(root, finished=finished)
    if run:
        for sid in victims:
            subprocess.run(["claude", "stop", sid], capture_output=True)
            subprocess.run(["claude", "rm", sid], capture_output=True)
    return {"pruned" if run else "would_prune": victims, "cleaned" if run else "would_clean": clean_retired(root, run=run)}


def shared_flag(root: Path) -> str:
    """Read access to the epic's shared context from any session; writes are still governed by the isolation hook."""
    shared_dir(root).mkdir(exist_ok=True)
    return f" --add-dir {shlex.quote(str(shared_dir(root)))}"


PERMISSION_MODES = {"auto", "acceptEdits", "manual", "dontAsk", "plan"}  # never bypassPermissions: the classifier is the safety net for unattended agents


def model_flags(fleet: dict, agent: dict | None = None) -> str:
    """--model, --effort and --permission-mode for a session: per agent, else per epic; the mode defaults to auto because a
    background session in manual mode waits forever on a prompt nobody sees."""
    chosen = {k: (agent or {}).get(k) or fleet.get(k) or default for k, default in (("model", "sonnet"), ("effort", "low"))}  # speed by default; fleet.json raises it
    mode = (agent or {}).get("permission_mode") or fleet.get("permission_mode") or "auto"
    flags = "".join(f" --{k} {shlex.quote(str(v))}" for k, v in chosen.items() if v)
    return flags + f" --permission-mode {mode if mode in PERMISSION_MODES else 'auto'}"


def start_contract(root: Path, agent: dict, fleet: dict) -> str:
    """Where each start dependency's work is, so the agent builds against it instead of guessing."""
    starts = deps(agent, "start")
    if not starts:
        return ""
    by_name = {a["name"]: a for a in fleet["agents"]}
    named = [f"{d} (PR: {read_status(root, by_name[d])['pr'] or 'see its outbox'}, branch {by_name[d]['branch']}, "
             f"status {read_status(root, by_name[d])['status']})" for d in starts if d in by_name]
    return (" Your start dependencies are at pr-open or done: " + "; ".join(named) + ". Read each PR (gh pr diff <url>) for the contract; "
            f"if one shares your repository, git fetch origin <its branch> and rebase onto it, then onto origin/{fleet.get('base', 'main')} "
            "once it merges; otherwise build against the PR's contract and the artifact it publishes.")


def merge_rule(fleet: dict) -> str:
    """The merge gate, said in words, so an agent neither guesses nor refuses."""
    if gates.parse(gates.encode(fleet))["merge"] == "auto":
        return "Merge rule: once your check is green and the /sdlc:wrap review is done, merge your own PR with gh pr merge --merge without asking."
    return "Merge rule: Do not merge your PR; when check is green and the wrap review is done, save Status pr-open and tell the orchestrator on the bus: the human or orchestrator merges."


def launch_command(root: Path, agent: dict, fleet: dict) -> str:
    name, epic = agent["name"], fleet["name"]
    workspace, repo = root / name, repo_dir(root, agent)
    base = fleet.get("base", "main")
    work = ("Work through every slice of your plan without stopping between them: after each commit go straight to the next slice. "
            "End your turn only when the brief is done, a gate is denied, or you need a decision only the human or the orchestrator can make, and say which.")
    where = publish_remote(root, agent)
    target = f"the remote named {where[0]} ({where[1]}; origin is the local checkout)" if where else "origin"
    if gates.parse(gates.encode(fleet))["push"] == "auto":
        push = (f"Pushing this branch ({agent['branch']}) is expected and approved for this epic: push to {target} with git push -u {where[0] if where else 'origin'} {agent['branch']}; never force-push. {work} "
                "When every slice is done, run /sdlc:wrap, then open the draft PR with /sdlc:pr open. As soon as you learn the PR merged, run /sdlc:pr done without asking.")
    else:
        push = (f"{work} When every slice is done, run /sdlc:wrap, then push and open the draft PR with /sdlc:pr open, pushing to {target} with git push -u {where[0] if where else 'origin'} {agent['branch']}; the push and PR gates ask the human, "
                "so wait for that approval and never work around a denial. As soon as you learn the PR merged, run /sdlc:pr done without asking (it cleans up and reports done to the orchestrator).")
    prompt = (f"You are fleet agent {name} of epic {epic}.{start_contract(root, agent, fleet)} {push} {merge_rule(fleet)} Start with /sdlc:init; then /sdlc:load if .sdlc/context.md exists, "
              f"otherwise read {workspace / 'BRIEF.md'} and start with /sdlc:orient. Read {shared_dir(root)} (the epic's resources: design, spec, contracts, decisions) "
              f"before deciding anything, and ask the orchestrator over the bus to change it. To change only your status or PR url (blocked, pr-open, done), run "
              f"python3 {Path(__file__).with_name('state.py')} status <value> [--pr <url>] instead of /sdlc:save. Run /sdlc:save before you stop.")
    env = " ".join(f"{k}={shlex.quote(v)}" for k, v in agent_env(root, agent, fleet).items())
    return f"cd {shlex.quote(str(repo))} && {env} claude --bg{session_flags(root, name, fleet)} {shlex.quote(prompt)}"


def agent_env(root: Path, agent: dict, fleet: dict) -> dict:
    """Environment every session of this agent runs with: its workspace, the fleet root and epic, and the autopilot switch."""
    extra = {k: str(v) for k, v in fleet.get("env", {}).items()}  # epic-level env, e.g. to scope a personal consent hook
    return {**extra, "SDLC_AGENT_WORKSPACE": str(root / agent["name"]), "SDLC_FLEET_ROOT": str(root), "SDLC_EPIC": fleet["name"],
            "SDLC_AGENT_NAME": agent["name"], "SDLC_GATES": gates.encode(fleet)}


def orchestrator_command(root: Path, fleet: dict) -> str:
    """The orchestrator is a session whose workspace is <root>/orchestrator: it may write only there, and coordinates through fleet.py and bus.py."""
    workspace = root / bus.ORCHESTRATOR
    workspace.mkdir(exist_ok=True)
    env = {**{k: str(v) for k, v in fleet.get("env", {}).items()}, "SDLC_AGENT_WORKSPACE": str(workspace), "SDLC_FLEET_ROOT": str(root),
           "SDLC_EPIC": fleet["name"], "SDLC_AGENT_NAME": bus.ORCHESTRATOR, "SDLC_GATES": gates.encode(fleet)}
    pin_settings(workspace, env, shared_dir(root))  # a wake via --resume does not re-pass inline env; the folder's own settings must carry it
    prompt = (f"You are the orchestrator of epic {fleet['name']} at {root}. You own {shared_dir(root)}, the epic's resources (design, spec, "
              f"contracts, decisions): read it to split the epic, keep it current. Run /sdlc:orchestrate and keep going until every agent is done "
              f"or you are blocked on a human; /sdlc:save before you stop.")
    pairs = " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items())
    return f"cd {shlex.quote(str(workspace))} && {pairs} claude --bg{session_flags(root, bus.ORCHESTRATOR, fleet)} {shlex.quote(prompt)}"


PUBLISH_REMOTES = ("github", "upstream")


def add_publish_remote(source: str, repo: Path) -> None:
    """A clone of a local checkout has that checkout as origin; give it the checkout's own remote too, named for where it points."""
    url = subprocess.run(["git", "-C", source, "remote", "get-url", "origin"], capture_output=True, text=True)
    target = url.stdout.strip()
    if target and "://" not in target and not re.match(r"^[\w.-]+@[\w.-]+:", target) and not target.startswith("/"):
        target = str((Path(source) / target).resolve())  # a relative origin means relative to the checkout, not to the clone
    if url.returncode == 0 and target and target != str(Path(source).resolve()):
        subprocess.run(["git", "-C", str(repo), "remote", "add", "github" if "github.com" in target else "upstream", target], capture_output=True)


def publish_remote(root: Path, agent: dict) -> tuple[str, str] | None:
    """(name, url) of the real remote a path clone was given, else None."""
    repo = repo_dir(root, agent)
    for name in PUBLISH_REMOTES:
        got = subprocess.run(["git", "-C", str(repo), "remote", "get-url", name], capture_output=True, text=True)
        url = (got.stdout or "").strip()  # a stubbed or failed run has no output
        if got.returncode == 0 and url:
            return name, url
    return None


def clone(root: Path, agent: dict, base: str) -> str:
    repo = repo_dir(root, agent)
    if repo.exists():
        return "exists"
    source = agent.get("repo") or agent.get("path")
    subprocess.run(["git", "clone", "--quiet", source, str(repo)], check=True)
    if agent.get("path") and not agent.get("repo"):
        add_publish_remote(source, repo)
    switched = subprocess.run(["git", "-C", str(repo), "switch", "-c", agent["branch"], f"origin/{base}"], capture_output=True)
    if switched.returncode != 0:
        subprocess.run(["git", "-C", str(repo), "switch", "-c", agent["branch"]], capture_output=True)
    return "cloned"


SDLC_RULES = ("Write(.sdlc/**)", "Edit(.sdlc/**)")
GATED_RULES = {"push": ("Bash(git push:*)",), "pr": ("Bash(gh pr create:*)",), "merge": ("Bash(gh pr merge:*)",)}


def managed_rules(fleet: dict) -> tuple[list[str], list[str]]:
    """(rules to allow, rules we own that must not stay): a command is pre-approved only while its gate is auto. guard.py still denies a bare force-push."""
    chosen = gates.parse(gates.encode(fleet))
    allowed = [r for g, rules in GATED_RULES.items() if chosen[g] == "auto" for r in rules]
    owned = [r for rules in GATED_RULES.values() for r in rules]
    return list(SDLC_RULES) + allowed, [r for r in owned if r not in allowed]


def pin_settings(folder: Path, env: dict, resources: Path, rules: tuple[list[str], list[str]] = ([], [])) -> None:
    """Every session started in this folder, launched or opened by hand, gets the fleet env, no nested worktree, and read access to resources/."""
    target = folder / ".claude" / "settings.local.json"
    target.parent.mkdir(exist_ok=True)
    current = _load(target, {})
    extra = sorted(set(current.get("permissions", {}).get("additionalDirectories", [])) | {str(resources)})
    allow = [r for r in current.get("permissions", {}).get("allow", []) if r not in rules[1] and r not in rules[0]] + rules[0]
    target.write_text(json.dumps({**current, "env": {**{k: v for k, v in current.get("env", {}).items() if k != "SDLC_GATES"}, **env},
                                  "worktree": {**current.get("worktree", {}), "bgIsolation": "none"},
                                  "permissions": {**current.get("permissions", {}), "additionalDirectories": extra, **({"allow": allow} if allow else {})}}, indent=2) + "\n")


def write_settings(root: Path, agent: dict, fleet: dict) -> None:
    """Pin the agent's workspace in the clone's own .claude/settings.local.json so any session opened there, not only a launched one, is isolated."""
    repo = repo_dir(root, agent)
    if not repo.exists():
        return
    pin_settings(repo, agent_env(root, agent, fleet), shared_dir(root), managed_rules(fleet))
    exclude = repo / ".git" / "info" / "exclude"
    if exclude.parent.exists() and ".claude/settings.local.json" not in (exclude.read_text() if exclude.exists() else ""):
        exclude.write_text((exclude.read_text() if exclude.exists() else "").rstrip("\n") + "\n.claude/settings.local.json\n")


SHARED = "resources"
SHARED_README = ("# Resources for this epic\n\nDrop design docs, specs, contracts, meeting notes and external references here. The orchestrator "
                 "reads them to split the epic into agents and keeps them current; every agent reads them before deciding anything. Only the "
                 "orchestrator and the human write here; an agent asks the orchestrator over the bus.\n")
ROOT_GITIGNORE = "# the fleet root versions its definition and resources, never the agent clones\n/*/\n!/resources/\n!/.sdlc/\n/.sdlc/*\n!/.sdlc/fleet.json\n"


def shared_dir(root: Path) -> Path:
    return root / SHARED


def seed_shared(root: Path, fleet: dict, source: Path) -> list[str]:
    """Create <root>/resources (and a root .gitignore) and copy in what fleet.json lists under "resources" (paths relative to the fleet.json); never overwrites."""
    target = shared_dir(root)
    target.mkdir(exist_ok=True)
    for path, text in ((root / ".gitignore", ROOT_GITIGNORE), (target / "README.md", SHARED_README)):
        if not path.exists():
            path.write_text(text)
    copied = []
    for item in fleet.get("resources", fleet.get("shared", [])):
        src = (source / item).resolve()
        dst = target / src.name
        if src.exists() and not dst.exists():
            (shutil.copytree if src.is_dir() else shutil.copy)(src, dst)
            copied.append(src.name)
    return copied


def init(fleet_path: Path, root: Path | None = None) -> dict:
    root = (root or fleet_path.resolve().parent).resolve()
    fleet = json.loads(fleet_path.read_text())
    (root / ".sdlc").mkdir(exist_ok=True)
    target = root / ".sdlc" / "fleet.json"
    if fleet_path.resolve() != target.resolve():
        if target.exists() and target.read_text() != fleet_path.read_text():
            shutil.copy(target, target.with_name(f"fleet.{int(time.time())}.json"))  # a re-run never loses the edited definition
        shutil.copy(fleet_path, target)
    seeded = seed_shared(root, fleet, fleet_path.resolve().parent)
    report = {a["name"]: prepare(root, a, fleet) for a in fleet["agents"]}
    trust = [str(repo_dir(root, a)) for a in fleet["agents"] if report[a["name"]] == "cloned"] + [str(root / bus.ORCHESTRATOR), str(shared_dir(root))]  # --add-dir refuses an untrusted folder
    return {"root": str(root), "agents": report, "resources": {"path": str(shared_dir(root)), "seeded": seeded},
            "trust_fleet": f"cd {shlex.quote(str(root))} && claude",  # one command first: Claude Code looks up the folder tree for a trusted ancestor
            "trust_once": [f"cd {shlex.quote(p)} && claude" for p in trust]}


def prepare(root: Path, agent: dict, fleet: dict) -> str:
    (root / agent["name"]).mkdir(exist_ok=True)
    (root / agent["name"] / "BRIEF.md").write_text(f"# {agent['name']}\n\n{agent.get('brief', '')}\n")
    try:
        outcome = clone(root, agent, fleet.get("base", "main"))
        write_settings(root, agent, fleet)
        return outcome
    except subprocess.CalledProcessError as e:
        return f"clone failed: {e}"


def launch(root: Path, args: list[str]) -> int:
    fleet = load_fleet(root)
    if "--run" in args and args[0] in held(root):
        return refuse_held(args[0])
    if args[0] == bus.ORCHESTRATOR:
        command = orchestrator_command(root, fleet)
    else:
        command = launch_command(root, next(a for a in fleet["agents"] if a["name"] == args[0]), fleet)
    print(command)
    return subprocess.run(command, shell=True).returncode if "--run" in args else 0


def retired_file(root: Path) -> Path:
    return root / bus.ORCHESTRATOR / "retired.json"


def retired(root: Path) -> set[str]:
    return set(_load(retired_file(root), []))


def held_file(root: Path) -> Path:
    return root / bus.ORCHESTRATOR / "held.json"


def held(root: Path) -> set[str]:
    """Paused agents: nothing wakes, launches or resets them until `resume`."""
    return set(_load(held_file(root), []))


def parked(root: Path) -> set[str]:
    """Agents no orchestrate step or broadcast may start or wake: retired or paused."""
    return retired(root) | held(root)


def known_agent(root: Path, args: list[str]) -> str | None:
    """The agent named first in args, or None after saying which names exist."""
    names = [a["name"] for a in load_fleet(root)["agents"]]
    if args and args[0] in names:
        return args[0]
    print(f"unknown agent {args[0] if args else ''!r}; one of {names}")
    return None


def pause(root: Path, args: list[str]) -> int:
    """`pause <agent>`. A busy session is not killed: it is told on the bus and its stop gate lets it end."""
    name = known_agent(root, args)
    if name is None:
        return 2
    _store(held_file(root), sorted(held(root) | {name}))
    if session_state(root, name) == "busy":
        bus.send((root, bus.ORCHESTRATOR), name, "you are paused: finish the step in hand, /sdlc:save and end your turn.")
    print(f"{name} is paused")
    return 0


def resume(root: Path, args: list[str]) -> int:
    name = known_agent(root, args)
    if name is None:
        return 2
    _store(held_file(root), sorted(held(root) - {name}))
    print(f"{name} is resumed; the next orchestrate --run may wake or launch it")
    return 0


def refuse_held(name: str) -> int:
    print(f"{name} is paused; run fleet.py resume {name} first")
    return 2


def active(root: Path) -> list[str]:
    """Agents a broadcast may wake: not retired, held or done."""
    gone = parked(root) | set(waves(root)["done"])
    return [a["name"] for a in load_fleet(root)["agents"] if a["name"] not in gone]


def launched_file(root: Path) -> Path:
    return root / bus.ORCHESTRATOR / "launched.json"


LAUNCH_GRACE = 300


def recently_launched(root: Path, name: str) -> bool:
    """A background session is not listed for a moment after `claude --bg` returns, so it must not read as lost yet."""
    at = _load(root / bus.ORCHESTRATOR / "launched_at.json", {}).get(name, 0)
    return time.time() - at < LAUNCH_GRACE


def is_lost(root: Path, agent: dict) -> bool:
    """Recorded as launched, yet no session exists and nothing was saved. Never judged when the session list is empty: a failed
    `claude agents` listing looks the same, and a second session in the same clone is worse than a late relaunch."""
    return (not recently_launched(root, agent["name"]) and bool(listed_sessions()) and session_state(root, agent["name"]) == "absent"
            and read_status(root, agent)["status"] in ("not-started", "no-workspace"))


def launch_new(root: Path, ready: list[str], *, run: bool) -> list[str]:
    """Launch READY agents not launched before; the launched set lives in orchestrator/launched.json."""
    fleet, path = load_fleet(root), launched_file(root)
    launched = set(_load(path, []))
    by_name = {a["name"]: a for a in fleet["agents"]}
    skip = parked(root)
    lost = {n for n in ready if n in launched and n in by_name and is_lost(root, by_name[n])}
    started = [name for name in ready if (name not in launched or name in lost) and name not in skip]
    ran = []
    for name in started:
        command = launch_command(root, next(a for a in fleet["agents"] if a["name"] == name), fleet)
        if run and subprocess.run(command, shell=True, check=False).returncode == 0:
            ran.append(name)
    _store(path, sorted(launched | set(ran)))
    if ran:
        stamps = root / bus.ORCHESTRATOR / "launched_at.json"
        _store(stamps, {**_load(stamps, {}), **{n: time.time() for n in ran}})
    return ran if run else started


def pr_merged(repo: Path, pr: str | None) -> bool | None:
    """GitHub's answer when it can give one: a squash or rebase merge leaves the branch's commits outside origin/<base>."""
    if not pr:
        return None
    try:
        out = subprocess.run(["gh", "pr", "view", pr, "--json", "state", "-q", ".state"], cwd=repo, capture_output=True, text=True)
    except OSError:
        return None
    return out.stdout.strip() == "MERGED" if out.returncode == 0 and out.stdout.strip() else None


def landed(root: Path, name: str) -> bool:
    """True when the agent's branch is already contained in origin/<base>: its PR merged, so its pr-open status is stale."""
    fleet = load_fleet(root)
    agent = next((a for a in fleet["agents"] if a["name"] == name), None)
    repo = repo_dir(root, agent) if agent else None
    if not agent or not repo or not repo.exists():
        return False
    verdict = pr_merged(repo, read_status(root, agent)["pr"])
    if verdict is not None:
        return verdict
    subprocess.run(["git", "fetch", "-q", "origin"], cwd=repo, capture_output=True)
    return subprocess.run(["git", "merge-base", "--is-ancestor", f"origin/{agent['branch']}", f"origin/{fleet.get('base', 'main')}"],
                          cwd=repo, capture_output=True).returncode == 0


def wake_reasons(root: Path, entry: dict) -> list[str]:
    name, reasons = entry["name"], []
    if bus.unread_count(root, name):
        reasons.append("you have unread fleet messages")
    if entry["status"] == "blocked" and not entry["cannot_land_until"]:
        reasons.append("every merge dependency landed: you may land now")
    if entry["status"] == "pr-open" and landed(root, name):
        reasons.append("your branch is on the base now: /sdlc:load and save **Status**: done")
    return reasons


def wake_waiting(root: Path, current: dict, *, run: bool) -> tuple[list[str], list[str]]:
    """Wake idle agents with unread messages, a landed merge dependency, a landed branch, or a session that stopped mid-brief."""
    woken, stalled = [], []
    gone = parked(root)
    for entry in (e for e in current["running"] if e["name"] not in gone):
        name, reasons = entry["name"], wake_reasons(root, entry)
        state = session_state(root, name)
        if entry["status"] == "in-progress" and not reasons and state in RECOVERABLE:
            reasons.append("your session stopped with **Status**: in-progress: /sdlc:load and resume, or save **Status**: blocked with the reason")
            stalled.append(name)
        text = "Fleet orchestrator: " + "; ".join(reasons) + ". Then continue your brief and /sdlc:save."
        if reasons and state in RECOVERABLE and (wake_now(root, name, text) if run else True):
            woken.append(name)
    return woken, stalled


def base_sha(root: Path, fleet: dict) -> str | None:
    """The base branch's tip as the origin sees it, read from any clone that exists."""
    for agent in fleet["agents"]:
        repo = repo_dir(root, agent)
        if repo.exists():
            out = subprocess.run(["git", "ls-remote", "origin", fleet.get("base", "main")], cwd=repo, capture_output=True, text=True)
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.split()[0]
    return None


def base_moved(root: Path, fleet: dict, *, run: bool) -> str | None:
    """When the base advanced (a PR merged), tell every agent to rebase and re-evaluate, and wake the idle ones."""
    marker, now = root / bus.ORCHESTRATOR / "base.sha", base_sha(root, fleet)
    before = marker.read_text().strip() if marker.exists() else None
    if now is None or now == before:
        return None
    marker.parent.mkdir(exist_ok=True)
    marker.write_text(now)
    if before is not None:
        fanout(root, f"base {fleet.get('base', 'main')} moved to {now[:12]}: /sdlc:load (your PR may be merged), then /sdlc:rebase, "
                     "/sdlc:check, and re-read your brief against what landed; /sdlc:save.", run=run)
    return now


def orchestrate(root: Path, *, run: bool) -> dict:
    """One orchestration step: launch the new READY wave, wake agents that are waited on, report the inbox and what to do next."""
    fleet, current = load_fleet(root), waves(root)
    moved = base_moved(root, fleet, run=run)
    started = launch_new(root, current["ready"], run=run)
    woken, stalled = wake_waiting(root, current, run=run)
    finished = len(current["done"]) == len(fleet["agents"])
    if run and not finished:
        start_watch(root)  # every step replaces a dead watcher
    behind = behind_base(root, current) if run else []
    ordered = order_rebase(root, behind, base_sha(root, fleet), run=run)
    pruned = prune(root, finished=finished, run=run)  # copies always; finished agents' sessions once the epic is done
    return {**current, "launched_now": started, "woken": woken, "stalled": stalled, "base_moved_to": moved, "behind_base": behind, "rebase_ordered": ordered, **pruned, "messages": bus.inbox(root, bus.ORCHESTRATOR), "epic_done": finished,
            "next": "all agents done: wrap the epic" if finished else "end your turn; status hooks and messages wake you"}


def snapshot(root: Path) -> str:
    """Comparable view of what the orchestrator waits on: every agent status plus the count of messages."""
    return json.dumps({"status": [read_status(root, a)["status"] for a in load_fleet(root)["agents"]], "messages": len(bus.all_messages(root))})


def wait_for_change(root: Path, seconds: float) -> bool:
    before, deadline = snapshot(root), time.time() + seconds
    while time.time() < deadline:
        time.sleep(5)
        if snapshot(root) != before:
            return True
    return False


def status_report(root: Path) -> dict:
    fleet = load_fleet(root)
    titles = {r.get("sessionId"): r.get("name") for r in listed_sessions()}
    ids = _load(sessions_file(root), {})
    return {"epic": fleet["name"], "watcher": "alive" if watcher_alive(root) else "dead", "agents": [{**read_status(root, a), "held": a["name"] in held(root), **session_label(a["name"], ids.get(a["name"]), titles)} for a in fleet["agents"]]}


def session_label(agent: str, sid: str | None, titles: dict) -> dict:
    """The agent's real session found by id, with whatever title it shows now (a session can lose its fleet name) and the agent it belongs to."""
    return {"session": {"id": sid[:8], "title": titles.get(sid), "agent": agent}} if sid else {}


def contains_base(repo: Path, base: str) -> bool:
    try:
        fetched = subprocess.run(["git", "fetch", "-q", "origin", "--", base], cwd=repo, capture_output=True, timeout=30).returncode == 0
        return not fetched or subprocess.run(["git", "merge-base", "--is-ancestor", f"origin/{base}", "HEAD"], cwd=repo, capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return True  # unknown is not reported: a stale origin ref must not produce a false "rebase" order


def behind_base(root: Path, current: dict) -> list[dict]:
    """pr-open agents whose branch lacks the base tip: two PRs green alone can break the base together. Merging is the human's
    act, so this only reports; GitHub branch protection enforces it."""
    fleet = load_fleet(root)
    by_name = {a["name"]: a for a in fleet["agents"]}
    return [{"name": e["name"], "advice": "rebase and recheck before merge"} for e in current["running"]
            if e["status"] == "pr-open" and repo_dir(root, by_name[e["name"]]).exists()
            and not contains_base(repo_dir(root, by_name[e["name"]]), fleet.get("base", "main"))]


def order_rebase(root: Path, behind: list[dict], tip: str | None, *, run: bool) -> list[str]:
    """Tell each behind agent, once per base tip, to rebase and re-check before its PR may merge, and wake it."""
    ordered = []
    for entry in behind:
        marker = root / bus.ORCHESTRATOR / "behind" / entry["name"]
        sent, woke = (root / bus.ORCHESTRATOR / "behind" / f"{entry['name']}.sent"), marker
        if not run or not tip or (woke.exists() and woke.read_text().strip() == tip):
            continue
        marker.parent.mkdir(parents=True, exist_ok=True)
        if not (sent.exists() and sent.read_text().strip() == tip):  # the message goes out once per tip; only the wake is retried
            bus.send((root, bus.ORCHESTRATOR), entry["name"], f"Your PR branch lacks base {tip[:12]}: /sdlc:rebase, /sdlc:check (a merge is denied until a check ran against that base), /sdlc:save pr-open, then tell the orchestrator on the bus.")
            sent.write_text(tip)
        if wake_now(root, entry["name"], "Fleet: new message, act on it, then /sdlc:save."):  # a busy or absent agent is woken again next step
            marker.write_text(tip)
            ordered.append(entry["name"])
    return ordered


WATCH_INTERVAL = 60


STALL_SECONDS = 600


def tell_owner(root: Path, text: str) -> None:
    """Reach the human: a desktop notification where there is one, always the log and the orchestrator's inbox."""
    log = root / bus.ORCHESTRATOR / "stalls.log"
    log.parent.mkdir(exist_ok=True)
    with log.open("a") as f:
        f.write(f"{dt.datetime.now(dt.timezone.utc).isoformat()} {text}\n")
    bus.send((root, bus.ORCHESTRATOR), bus.ORCHESTRATOR, text)
    if shutil.which("osascript"):
        script = f"display notification {json.dumps(text)} with title \"sdlc fleet: blocked on you\""
        try:
            subprocess.run(["osascript", "-e", script], capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass  # the log and the inbox already carry it


def stall_alarms(root: Path, listing: list[dict]) -> list[str]:
    """Tell the owner once about each agent that has waited on a human (permission, trust, a question) for over STALL_SECONDS."""
    if not listing:  # claude could not be listed: tell nobody and forget nothing
        return []
    path = root / bus.ORCHESTRATOR / "stalls.json"
    told = _load(path, {})
    sent = []
    for name in active(root):
        row = next((r for r in listing if r.get("name") == session_name(root, name)), None)
        quiet = quiet_seconds(row) if row and row.get("status") == "waiting" else None
        key = f"{row.get('sessionId')}:{row.get('waitingFor')}" if row else ""
        if quiet is None or quiet < STALL_SECONDS or told.get(name) == key:
            continue
        told[name] = key
        tell_owner(root, f"{name} has waited {int(quiet // 60)} min on you ({row.get('waitingFor') or 'input'}): open session {row['name']} ({str(row.get('sessionId'))[:8]}) with `claude attach {str(row.get('sessionId'))[:8]}` or in claude agents.")
        sent.append(name)
    _store(path, {n: k for n, k in told.items() if n in sent or any(k == f"{r.get('sessionId')}:{r.get('waitingFor')}" for r in listing)})
    return sent


def watch_signature(root: Path) -> str:
    """What changes when something happens outside any session: the base tip (a PR merged on GitHub), each status, and the
    orchestrator's unread count (a message sent while it was busy, whose wake had no effect, is retried once it is idle)."""
    statuses = ",".join(f"{a['name']}={read_status(root, a)['status']}" for a in load_fleet(root)["agents"])
    return f"{base_sha(root, load_fleet(root))}|{statuses}|unread={bus.unread_count(root, bus.ORCHESTRATOR)}"


def watch_step(root: Path) -> dict:
    """One orchestrate step; a failing one is logged, and the orchestrator is still woken to look."""
    try:
        return orchestrate(root, run=True)
    except Exception:
        log_watch_error(root)
        return {}


def watch_tick(root: Path, last: str | None, owed: bool) -> tuple[str, bool, bool]:
    """One poll: (signature, a wake is still owed, the epic is done). With no earlier signature there is nothing to compare."""
    now = watch_signature(root)
    stall_alarms(root, listed_sessions())
    last = last or now
    unread = bus.unread_count(root, bus.ORCHESTRATOR)
    if (now != last and (unread or now.rsplit("|", 1)[0] != last.rsplit("|", 1)[0])) or owed:  # reading the messages alone wakes nobody
        step = watch_step(root) if now != last else {}
        woke = wake_now(root, bus.ORCHESTRATOR, "Fleet: something changed outside the sessions (a merge, a status or a message); run fleet.py orchestrate --run.")
        if step.get("epic_done"):
            return now, False, True
        owed = not woke and unread > 0  # a wake that had no effect (busy) is retried until read
    return now, owed, False


def log_watch_error(root: Path) -> None:
    log = root / bus.ORCHESTRATOR / "watch.log"
    log.parent.mkdir(exist_ok=True)
    with log.open("a") as f:
        f.write(f"{dt.datetime.now(dt.timezone.utc).isoformat()} {traceback.format_exc()}")


def watch(root: Path) -> int:
    """Background poller started by `up` and `orchestrate`: when a merge or status change happens that no hook saw (a PR merged on
    GitHub), run one orchestrate step, which wakes whoever is waiting, and wake the orchestrator. A failed poll is logged to
    orchestrator/watch.log and retried; exits when the epic is done or the fleet is gone."""
    try:
        last = watch_signature(root)
    except Exception:  # the watcher must outlive any one bad read
        log_watch_error(root)
        last = None
    owed = False
    while True:
        time.sleep(WATCH_INTERVAL)
        if not (root / ".sdlc" / "fleet.json").exists():
            return 0
        try:
            last, owed, done = watch_tick(root, last, owed)
        except Exception:
            log_watch_error(root)
            continue
        if done:
            return 0


def watcher_alive(root: Path) -> bool:
    try:
        os.kill(int((root / bus.ORCHESTRATOR / "watch.pid").read_text()), 0)
        return True
    except (OSError, ValueError):
        return False


def start_watch(root: Path) -> None:
    """One watcher per fleet, recorded by pid; a dead pid is replaced."""
    if watcher_alive(root):
        return
    pid_file = root / bus.ORCHESTRATOR / "watch.pid"
    pid_file.parent.mkdir(exist_ok=True)
    proc = subprocess.Popen([sys.executable, __file__, "watch"], cwd=root, start_new_session=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pid_file.write_text(str(proc.pid))


def up(root: Path, *, run: bool) -> dict:
    """Make sure the orchestrator session exists and is awake: launch it when absent, wake it when idle, leave it when busy;
    and keep the merge watcher running."""
    if run:
        start_watch(root)
    state = session_state(root, bus.ORCHESTRATOR)
    if state == "busy":
        return {"orchestrator": "busy"}
    if state == "absent":
        command = orchestrator_command(root, load_fleet(root))
        if run:
            subprocess.run(command, shell=True, check=False)
        return {"orchestrator": "launched" if run else "absent", "command": command}
    text = "Fleet: run fleet.py orchestrate --run, continue /sdlc:orchestrate."
    return {"orchestrator": state, "woken": wake_now(root, bus.ORCHESTRATOR, text) if run else None}


def wake_active(root: Path, *, run: bool) -> dict:
    """Wake every idle agent that is neither done nor retired; the message itself is already on the bus."""
    text = "Fleet: new broadcast, act on the message shown to you, then /sdlc:save."
    woken = [name for name in active(root) if session_state(root, name) in WAKEABLE and (wake_now(root, name, text) if run else True)]
    return {"woken": woken}


def fanout(root: Path, text: str, *, run: bool) -> dict:
    """Broadcast from the orchestrator identity, then wake every idle agent so nobody waits."""
    if run:
        bus.send((root, bus.ORCHESTRATOR), "all", text)
    woken = []
    for name in active(root):
        text = "Fleet: new broadcast, act on the message shown to you, then /sdlc:save."
        if session_state(root, name) in WAKEABLE and (wake_now(root, name, text) if run else True):
            woken.append(name)
    return {"sent_to": "all", "woken": woken}


def wake(root: Path, args: list[str]) -> int:
    if args and args[0] in retired(root):
        print(f"{args[0]} is retired; it is not woken")
        return 2
    if args and args[0] in held(root):
        return refuse_held(args[0])
    text = " ".join(a for a in args[1:] if a != "--run") or "Fleet: new messages, act on them and continue your brief."
    command = wake_command(root, args[0], text)
    print(command or f"no session found named {session_name(root, args[0])}; launch it first")
    if "--run" in args and command:
        return 0 if wake_now(root, args[0], text) else 1
    return 0 if command else 1


def report(root: Path, cmd: str, args: list[str]) -> dict:
    """The JSON-returning commands, keyed by name."""
    run, text = "--run" in args, " ".join(a for a in args if a != "--run")
    if cmd == "orchestrate" and "--wait" in args:
        return {"changed": wait_for_change(root, float(args[args.index("--wait") + 1]))}
    table = {"fanout-wake": lambda: wake_active(root, run=run), "up": lambda: up(root, run=run), "fanout": lambda: fanout(root, text, run=run), "prune": lambda: prune(root, finished="--done" in args, run=run),
             "orchestrate": lambda: orchestrate(root, run=run), "waves": lambda: waves(root)}
    return table.get(cmd, lambda: status_report(root))()


def agent_row(root: Path, name: str, status: dict, listing: list[dict]) -> list[str]:
    """One table line: the session is found by its recorded id, so a retitled one still reads as its agent."""
    row = row_of(listing, session_id(root, name, listing))
    label = status.get("status", "-") + (" (paused)" if name in held(root) else "")
    return [name, label, session_state(root, name, listing), ((row or {}).get("name") or "-")[:60], status.get("pr") or "-"]


def agents_table(root: Path) -> str:
    listing = listed_sessions()
    rows = [["AGENT", "STATUS", "SESSION", "TITLE", "PR"]]
    rows += [agent_row(root, a["name"], read_status(root, a), listing) for a in load_fleet(root)["agents"]]
    rows.append(agent_row(root, bus.ORCHESTRATOR, {}, listing))
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(cell.ljust(w) for cell, w in zip(r, widths)).rstrip() for r in rows)


def view(root: Path, *, run: bool) -> int:
    """The fleet's table, then the agent view filtered to its sessions (whose titles may not name them): prints the command, or opens it with --run."""
    print(agents_table(root), flush=True)
    command = ["claude", "agents", "--cwd", str(root)]
    if not run:
        print(" ".join(shlex.quote(c) for c in command))
        return 0
    return subprocess.call(command)


def ide(root: Path, args: list[str]) -> int:
    """Open an agent's own clone (or a file in it) in the IDE: `ide <agent|orchestrator> [file[:line]] [--print]`."""
    fleet = _load(root / ".sdlc" / "fleet.json", {"agents": []})
    name = args[0] if args else ""
    agent = next((a for a in fleet["agents"] if a["name"] == name), None)
    place = repo_dir(root, agent) if agent else root / bus.ORCHESTRATOR if name == bus.ORCHESTRATOR else None
    if place is None:
        print(f"unknown agent {name!r}; one of {[a['name'] for a in fleet['agents']] + [bus.ORCHESTRATOR]}")
        return 2
    rest = [a for a in args[1:] if a != "--print"]
    target = str(place / rest[0]) if rest else str(place)
    return subprocess.call([sys.executable, str(Path(__file__).with_name("ide.py")), target] + [a for a in args[1:] if a == "--print"])


def git_out(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True).stdout.strip()


def landed_on(repo: Path, branch: str, base: str) -> bool:
    """True only when the branch's work is provably on the remote base: every commit has a patch-equal commit there (rebase
    merge), or each file the branch changed is byte-identical on the base (squash merge). Anything unproven is not landed."""
    if not git_out(repo, "rev-parse", "--verify", "-q", base):
        return False
    if not any(line.startswith("+") for line in git_out(repo, "cherry", base, branch).splitlines()):
        return True
    point = git_out(repo, "merge-base", base, branch)
    listed = git_out(repo, "-c", "core.quotePath=false", "diff", "-z", "--no-renames", "--name-only", point, branch) if point else ""
    files = [f for f in listed.split("\0") if f]  # NUL-separated and unquoted, so every changed path (renames included) is a real pathspec
    return bool(files) and subprocess.run(["git", "-C", str(repo), "--literal-pathspecs", "diff", "--quiet", base, branch, "--", *files]).returncode == 0


def unpushed(repo: Path, base: str | None = None) -> list[str]:
    """Local commits or changes that would be lost with the clone: uncommitted files and commits on no remote branch, minus
    branches whose work already landed on origin/<base> through a squash or rebase merge."""
    lost = git_out(repo, "status", "--porcelain").splitlines()
    for branch in git_out(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines():
        commits = git_out(repo, "log", "--oneline", branch, "--not", "--remotes").splitlines()
        if commits and not (base and landed_on(repo, branch, f"origin/{base}")):
            lost += commits
    return list(dict.fromkeys(lost))


def retire_plan(root: Path, agent: dict, args: list[str]) -> dict:
    repo, sid = repo_dir(root, agent), session_id(root, agent["name"])
    lost = unpushed(repo, load_fleet(root).get("base")) if repo.exists() and "--delete-clone" in args else []
    keep = "--delete-clone" not in args or bool(lost)
    size = clean_clone(repo, clean_names(root), run=False) if keep else {"freed_bytes": tree_bytes(repo.parent) if repo.exists() else 0}
    return {"agent": agent["name"], "session": sid[:8] if sid else None, "clone": "kept" if keep else str(repo), "unpushed": lost,
            "freed_bytes": size["freed_bytes"], "freed": human(size["freed_bytes"]), "clean": clean_names(root) if keep else []}


def retire_run(root: Path, plan: dict) -> None:
    if plan["session"] and os.environ.get("SDLC_AGENT_NAME") == plan["agent"]:
        later = f"sleep 20; claude stop {plan['session']}; claude rm {plan['session']}"  # retiring itself: let this turn end first
        subprocess.Popen(["sh", "-c", later], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif plan["session"]:
        stop_and_wait(root, plan["agent"])
        subprocess.run(["claude", "rm", plan["session"]], capture_output=True)
    if plan["clone"] != "kept":
        shutil.rmtree(Path(plan["clone"]).parent)
    elif os.environ.get("SDLC_AGENT_NAME") != plan["agent"]:  # a self-retiring agent's session is still running; prune cleans its clone later
        clean_clone(repo_dir(root, next(a for a in load_fleet(root)["agents"] if a["name"] == plan["agent"])), plan["clean"], run=True)
    _store(retired_file(root), sorted(retired(root) | {plan["agent"]}))


def retire(root: Path, args: list[str]) -> int:
    """`retire <agent> [--force] [--delete-clone] [--run]`: end a done agent's session and drop it from the agent view; the
    clone stays unless --delete-clone, which refuses while anything is unpushed; the fleet.json record stays for dependents."""
    name = known_agent(root, args)
    if name is None:
        return 2
    agent = next(a for a in load_fleet(root)["agents"] if a["name"] == name)
    status = read_status(root, agent)["status"]
    if status != "done" and "--force" not in args:
        print(f"{agent['name']} is {status}, not done; pass --force to retire it anyway")
        return 2
    plan = retire_plan(root, agent, args)
    if "--run" in args:
        retire_run(root, plan)
    print(json.dumps({("retired" if "--run" in args else "would_retire"): plan}, indent=2))
    return 0


def backup_work(repo: Path, name: str) -> str | None:
    """Commit everything on a local backup branch, so a reset never loses work; None when there was nothing to keep."""
    git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True)
    if not unpushed(repo):
        return None
    branch = f"backup/{name}-{time.strftime('%Y%m%d-%H%M%S')}"
    git("switch", "-c", branch)
    git("add", "-A", "--", ".", ":(exclude).sdlc")
    git("commit", "-q", "--no-verify", "-m", f"backup of {name} before fleet reset")
    return branch


def reset_run(root: Path, agent: dict, fleet: dict) -> str | None:
    repo, name = repo_dir(root, agent), agent["name"]
    if session_id(root, name):
        stop_and_wait(root, name)
        subprocess.run(["claude", "rm", session_id(root, name)[:8]], capture_output=True)
    kept = backup_work(repo, name)
    subprocess.run(["git", "-C", str(repo), "fetch", "-q", "origin"], capture_output=True)
    subprocess.run(["git", "-C", str(repo), "switch", "-f", "-C", agent["branch"], f"origin/{fleet.get('base', 'main')}"], capture_output=True)
    shutil.rmtree(repo / ".sdlc", ignore_errors=True)
    for path in (launched_file(root), retired_file(root)):
        _store(path, [n for n in _load(path, []) if n != name])
    write_settings(root, agent, fleet)
    return kept


def relaunch(root: Path, name: str) -> int:
    """Launch again and record it, so the next orchestrate step does not start a second session."""
    code = launch(root, [name, "--run"])
    if code == 0:
        _store(launched_file(root), sorted(set(_load(launched_file(root), [])) | {name}))
    return code


RENAMED = "Fleet: your session was restarted to restore its name. /sdlc:load, rerun anything that was cut off, then continue your brief."


def unrenamable(listing: list[dict], row: dict | None, wanted: str) -> tuple[str, int] | None:
    """Why this session is not renamed now, with the exit code; None when it can be."""
    if not listing:
        return "cannot list sessions (claude agents); nothing was changed", 1
    if row is None or row.get("name") == wanted:
        return f"{wanted}: nothing to rename (a session without a job record gets its name back on its next wake)", 0
    if row.get("status") == "busy":
        return f"{wanted} is busy as {row.get('name')!r}; rename it once it is idle or stopped", 1
    return None


def rename_run(root: Path, name: str, sid: str, row: dict) -> int:
    """Stop, drop the job record, wake; the wake restores the name when the record is gone."""
    if alive(row) and not stop_and_wait(root, name):
        print(f"{name}: its process did not stop; nothing was removed")
        return 1
    subprocess.run(["claude", "rm", sid[:8]], capture_output=True)
    after = listed_sessions()
    if not after:  # a bare wake here would lose the name for good; the next wake that can list restores it
        print(f"{name}: removal unconfirmed, claude could not be listed; not woken. When `claude agents` works: fleet.py wake {name} --run")
        return 1
    refused = row_of(after, sid) is not None
    outcome = {"not_renamed": name, "reason": "claude rm refused: the session is still listed"} if refused else {"renamed": name}
    woken = wake_now(root, name, RENAMED)  # a refused removal wakes bare, so the agent is never left stopped
    print(json.dumps({**outcome, "woken": woken}, indent=2))
    return 0 if woken and not refused else 1


def rename(root: Path, args: list[str]) -> int:
    """`rename <agent|orchestrator> [--run]`: give a retitled session its fleet name back. Nothing renames a session in place, so
    this drops its job record (`claude rm`: the conversation stays, the job's temp folder goes) and wakes it with its launch flags."""
    name = bus.ORCHESTRATOR if args[:1] == [bus.ORCHESTRATOR] else known_agent(root, args)
    if name is None:
        return 2
    if name in held(root):
        return refuse_held(name)
    listing = listed_sessions()
    sid, wanted = session_id(root, name, listing), session_name(root, name)
    row = row_of(listing, sid)
    blocked = unrenamable(listing, row, wanted)
    if blocked:
        print(blocked[0])
        return blocked[1]
    if "--run" in args:
        return rename_run(root, name, sid, row)
    print(json.dumps({"would_rename": name, "from": row.get("name"), "to": wanted, "deletes": "the session's job folder and its tmp files; the conversation is kept"}, indent=2))
    return 0


def reset(root: Path, args: list[str]) -> int:
    """`reset <agent> [--run]`: stop the session, keep any work on a local backup branch, put the clone back on a fresh branch
    from the base, clear its .sdlc state, and relaunch it with the same brief. Without --run, print the plan only."""
    name = known_agent(root, args)
    if name is None:
        return 2
    fleet = load_fleet(root)
    agent = next(a for a in fleet["agents"] if a["name"] == name)
    if "--run" not in args:
        lost = unpushed(repo_dir(root, agent)) if repo_dir(root, agent).exists() else []
        print(json.dumps({"would_reset": agent["name"], "backup_branch_for": lost, "relaunch_on": agent["branch"]}, indent=2))
        return 0
    if agent["name"] in held(root):
        return refuse_held(agent["name"])
    kept = reset_run(root, agent, fleet)
    print(json.dumps({"reset": agent["name"], "work_kept_on": kept}, indent=2))
    return relaunch(root, agent["name"])


def dispatch(root: Path, cmd: str, args: list[str]) -> int:
    if cmd == "watch":
        return watch(root)
    if cmd == "pause":
        return pause(root, args)
    if cmd == "resume":
        return resume(root, args)
    if cmd == "reset":
        return reset(root, args)
    if cmd == "rename":
        return rename(root, args)
    if cmd == "retire":
        return retire(root, args)
    if cmd == "ide":
        return ide(root, args)
    if cmd == "agents":
        print(agents_table(root))
        return 0
    if cmd == "view":
        return view(root, run="--run" in args)
    if cmd == "launch":
        return launch(root, args)
    if cmd == "wake":
        return wake(root, args)
    print(json.dumps(report(root, cmd, args), indent=2))
    return 0


def bootstrap(root: Path, name: str | None = None) -> Path:
    """An empty fleet in this folder, so the orchestrator can start before any agent exists; /sdlc:orchestrate defines them."""
    if name and not re.fullmatch(r"[\w.-]+", name):
        raise SystemExit(f"epic name {name!r} may contain only letters, digits, '.', '_' and '-'")
    draft = root / "fleet.json"
    if not draft.exists():
        draft.write_text(json.dumps({"name": name or root.name, "agents": []}, indent=2) + "\n")
    init(draft, root)
    return root


def epic_name(args: list[str]) -> str | None:
    """`--name X`, `--name=X`, or (kept) the first bare word."""
    for i, a in enumerate(args):
        if a == "--name":
            return args[i + 1] if i + 1 < len(args) else None
        if a.startswith("--name="):
            return a.split("=", 1)[1] or None
    return next((a for a in args if not a.startswith("--")), None)


def main(argv: list[str]) -> int:
    cmd, args = (argv[0] if argv else "status"), argv[1:]
    if cmd == "init":
        if not args or args[0] in ("-h", "--help") or args[0].startswith("--"):
            print("usage: fleet.py init <fleet.json> [--root <dir>]")
            return 0 if args and args[0] in ("-h", "--help") else 2
        root_arg = Path(args[args.index("--root") + 1]) if "--root" in args else None
        print(json.dumps(init(Path(args[0]), root_arg), indent=2))
        return 0
    root = find_root(Path(os.environ.get("SDLC_FLEET_ROOT") or Path.cwd()))
    if root is None and cmd == "up":
        root = bootstrap(Path(os.environ.get("SDLC_FLEET_ROOT") or Path.cwd()).resolve(), epic_name(args))
    if root is None:
        print("no .sdlc/fleet.json found here or above; run: fleet.py init <fleet.json>")
        return 2
    return dispatch(root, cmd, args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
