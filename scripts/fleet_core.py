"""Fleet state: paths, status from saved context and GitHub, dependency waves, held and retired agents, launch flags."""
from __future__ import annotations

import bus
import gates
import json
import os
import re
import shlex
import subprocess
from pathlib import Path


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


AGENT_NAME = re.compile(r"[\w-][\w.-]*")  # a name is a folder under the root: never ".", ".." or a path


def checked(fleet: dict) -> dict:
    for agent in fleet.get("agents", []):
        if not AGENT_NAME.fullmatch(str(agent.get("name", ""))):
            raise SystemExit(f"fleet.json: agent name {agent.get('name')!r} may contain only letters, digits, '.', '_' and '-', and may not start with '.'")
    return fleet


def load_fleet(root: Path) -> dict:
    return checked(json.loads((root / ".sdlc" / "fleet.json").read_text()))


def repo_dir(root: Path, agent: dict) -> Path:
    source = agent.get("repo") or agent.get("path", "")
    return root / agent["name"] / Path(source.rstrip("/")).name.removesuffix(".git")


def reaped_file(root: Path) -> Path:
    """Done agents whose worktree was cleaned away: their status outlives the folder it was read from."""
    return root / bus.ORCHESTRATOR / "reaped.json"


def read_status(root: Path, agent: dict) -> dict:
    repo = repo_dir(root, agent)
    if not repo.exists() and (record := _load(reaped_file(root), {}).get(agent["name"])):
        return {"name": agent["name"], "status": "done", "pr": record.get("pr"), "path": str(repo)}
    sdlc = repo / ".sdlc"
    status, pr = "not-started", None
    if (sdlc / "context.md").exists():
        line = next((l for l in (sdlc / "context.md").read_text().splitlines() if l.startswith("**Status**")), "")
        status = line.split(":", 1)[-1].strip() or "in-progress"
    head, _, detail = status.partition(":")
    gate = detail.strip() if head == "blocked" and detail.strip() in gates.ACTIONS else None
    status = "blocked" if head == "blocked" else status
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
    if status in ("in-progress", "blocked") and repo.exists() and (own := own_pr(sdlc, pr if hooked else None)) \
            and merged_on_github(repo, agent, own) and nothing_newer(repo, own, _load(root / ".sdlc" / "fleet.json", {}).get("base", "main")):
        status, pr = "done", own  # its work merged while it was blocked or still saying in-progress
    found = {"name": agent["name"], "status": status if repo.exists() else "no-workspace", "pr": pr, "path": str(repo)}
    return {**found, "gate": gate} if gate and found["status"] == "blocked" else found


def _merged_marker(sdlc: Path, pr: str) -> bool:
    """This PR is already recorded as merged: a stale pr_url from earlier work must not lift a working agent to pr-open."""
    marker = sdlc / "merged"
    return marker.exists() and marker.read_text().strip() == pr


PR_URL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")


def own_pr(sdlc: Path, hooked: str | None) -> str | None:
    """The agent's own PR: from the gh pr create hook, else its saved **PR** line. A URL mentioned elsewhere proves nothing."""
    context = sdlc / "context.md"
    lines = context.read_text().splitlines() if context.exists() else []
    saved = next((PR_URL.search(l) for l in lines if l.startswith("**PR**")), None)
    return hooked or (saved.group(0) if saved else None)


def nothing_newer(repo: Path, pr: str, base: str) -> bool:
    """No changed or new file and no commit beyond what merged: HEAD is inside the base or the PR's head. Unknown is False."""
    git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True)
    status = git("status", "--porcelain")
    if status.returncode != 0 or status.stdout.strip():
        return False
    if git("merge-base", "--is-ancestor", "HEAD", f"origin/{base}").returncode == 0:
        return True
    head = gh_out(repo, "pr", "view", pr, "--json", "headRefOid", "-q", ".headRefOid")
    return bool(head) and git("merge-base", "--is-ancestor", "HEAD", head).returncode == 0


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
        gate = {"gate": status[name]["gate"]} if status[name].get("gate") else {}
        return "running", {"name": name, "status": current, "pr": status[name]["pr"], "cannot_land_until": waits, **gate}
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


def cache_env(root: Path, fleet: dict) -> dict:
    """Build and browser caches one fleet shares. npm, pnpm and uv keep their per-user caches, which every agent already shares;
    browsers move here only when the user has none yet, so nothing installed is downloaded twice. fleet.json "env" wins."""
    cache, home = root / SHARED_CACHE, Path(os.path.expanduser("~"))
    env = {"TURBO_CACHE_DIR": str(cache / "turbo")}
    if not any((home / p / "ms-playwright").is_dir() for p in ("Library/Caches", ".cache")) and not os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(cache / "ms-playwright")
    return {**env, **{k: str(v) for k, v in fleet.get("env", {}).items()}}


SHARED_CACHE = ".sdlc/cache"


def agent_env(root: Path, agent: dict, fleet: dict) -> dict:
    """Environment every session of this agent runs with: its workspace, the fleet root and epic, and the autopilot switch."""
    return {**cache_env(root, fleet),  # fleet caches, then epic-level env, e.g. to scope a personal consent hook
            "SDLC_AGENT_WORKSPACE": str(root / agent["name"]), "SDLC_FLEET_ROOT": str(root), "SDLC_EPIC": fleet["name"],
            "SDLC_AGENT_NAME": agent["name"], "SDLC_GATES": gates.encode(fleet)}


SHARED = "resources"


def shared_dir(root: Path) -> Path:
    return root / SHARED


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


def standing_names(root: Path) -> list[str]:
    """Standing agents live beside "agents", so nothing that walks the epic ever counts them."""
    return [s["name"] for s in _load(root / ".sdlc" / "fleet.json", {}).get("standing", []) if isinstance(s, dict) and s.get("name")]


def known_agent(root: Path, args: list[str]) -> str | None:
    """The agent named first in args, or None after saying which names exist."""
    names = [a["name"] for a in load_fleet(root)["agents"]]
    if args and args[0] in names:
        return args[0]
    print(f"unknown agent {args[0] if args else ''!r}; one of {names}")
    return None


def refuse_held(name: str) -> int:
    print(f"{name} is paused; run fleet.py resume {name} first")
    return 2


def active(root: Path) -> list[str]:
    """Agents a broadcast may wake: not retired, held or done."""
    gone = parked(root) | set(waves(root)["done"])
    return [a["name"] for a in load_fleet(root)["agents"] if a["name"] not in gone]


def launched_file(root: Path) -> Path:
    return root / bus.ORCHESTRATOR / "launched.json"
