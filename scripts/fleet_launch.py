"""Fleet launch: clones, settings, the launch prompt and the commands that start an agent or the orchestrator."""
from __future__ import annotations

import bus
import gates
import trust
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from fleet_single import BUSY, record_started, refuse_second, start, step
from fleet_deps import provide_all
from fleet_disk import refusal
from fleet_core import _load, agent_env, deps, held, load_fleet, reaped_file, read_definition, read_status, refuse_held, repo_dir, shared_dir
from fleet_sessions import session_flags
from fleet_store import add_publish_remote, clone, store_dir, trust_folder  # noqa: F401  (fleet re-exports them)
from state import exclude_file, exclude_from_git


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


def self_merges(root: Path, fleet: dict) -> bool:
    return gates.merge_by(fleet, root) == "agent" and gates.parse(gates.encode(fleet))["merge"] == "auto"


def merge_rule(root: Path, fleet: dict) -> str:
    """Who merges, said in words, so an agent neither guesses nor refuses."""
    if self_merges(root, fleet):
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
    remote, branch = where[0] if where else "origin", agent["branch"]
    alone = (f"Run each gated action (git push, gh pr create, gh pr merge, branch delete) on its own as one command, with git -C {shlex.quote(str(repo))} "
             f"and no cd prefix, so the gate can approve it. Push only {branch}, only to {remote}. After a push, merge the base in (git merge origin/{base}) and "
             f"push normally: never rebase a pushed branch; a lease push is a last resort the owner runs.")
    ready = self_merges(root, fleet) or gates.merge_by(fleet, root) == "orchestrator"  # whoever merges it, a draft cannot be merged
    pr = "a ready PR (/sdlc:pr open, then gh pr ready)" if ready else "the draft PR with /sdlc:pr open"
    if gates.parse(gates.encode(fleet))["push"] == "auto":
        push = (f"Pushing this branch ({agent['branch']}) is expected and approved for this epic: push to {target} with git push -u {remote} {branch}; never force-push. {work} "
                f"When every slice is done, run /sdlc:wrap, then open {pr}. As soon as you learn the PR merged, run /sdlc:pr done without asking.")
    else:
        push = (f"{work} When every slice is done, run /sdlc:wrap, then push and open {pr}, pushing to {target} with git push -u {remote} {branch}; the push and PR gates ask the human, "
                "so wait for that approval and never work around a denial. As soon as you learn the PR merged, run /sdlc:pr done without asking (it cleans up and reports done to the orchestrator).")
    prompt = (f"You are fleet agent {name} of epic {epic}.{start_contract(root, agent, fleet)} {push} {alone} {merge_rule(root, fleet)} Start with /sdlc:init; then /sdlc:load if .sdlc/context.md exists, "
              f"otherwise read {workspace / 'BRIEF.md'} and start with /sdlc:orient. "
              "If the brief is ambiguous or touches stored data, run /sdlc:clarify and put its questions to the orchestrator over the bus before planning; "
              "when a test or command fails for a reason you cannot see in one look, run /sdlc:debug instead of retrying. "
              f"Read {shared_dir(root)} (the epic's resources: design, spec, contracts, decisions) "
              f"before deciding anything, and ask the orchestrator over the bus to change it. To change only your status or PR url (blocked, pr-open, done), run "
              f"python3 {Path(__file__).with_name('state.py')} status <value> [--pr <url>] instead of /sdlc:save. Run /sdlc:save before you stop.")
    env = " ".join(f"{k}={shlex.quote(v)}" for k, v in agent_env(root, agent, fleet).items())
    return f"cd {shlex.quote(str(repo))} && {env} claude --bg{session_flags(root, name, fleet)} {shlex.quote(prompt)}"


def pin_orchestrator(root: Path, fleet: dict) -> dict:
    """The orchestrator's environment, pinned in its folder: a wake via --resume does not re-pass inline env."""
    workspace = root / bus.ORCHESTRATOR
    workspace.mkdir(exist_ok=True)
    env = {**{k: str(v) for k, v in fleet.get("env", {}).items()}, "SDLC_AGENT_WORKSPACE": str(workspace), "SDLC_FLEET_ROOT": str(root),
           "SDLC_EPIC": fleet["name"], "SDLC_AGENT_NAME": bus.ORCHESTRATOR, "SDLC_GATES": gates.encode(fleet)}
    pin_settings(workspace, env, shared_dir(root))
    return env


def sync(root: Path) -> dict:
    """Re-pin every existing clone and the orchestrator's folder from fleet.json, so settings and allow rules match the gates of now."""
    fleet = load_fleet(root)
    agents = [a for a in fleet["agents"] if repo_dir(root, a).exists()]
    for agent in agents:
        write_settings(root, agent, fleet)
    pin_orchestrator(root, fleet)
    return {"pinned": [a["name"] for a in agents] + [bus.ORCHESTRATOR]}


def orchestrator_command(root: Path, fleet: dict) -> str:
    """The orchestrator is a session whose workspace is <root>/orchestrator: it may write only there, and coordinates through fleet.py and bus.py."""
    workspace = root / bus.ORCHESTRATOR
    env = pin_orchestrator(root, fleet)
    prompt = (f"You are the orchestrator of epic {fleet['name']} at {root}. You own {shared_dir(root)}, the epic's resources (design, spec, "
              f"contracts, decisions): read it to split the epic, keep it current. Run /sdlc:orchestrate and keep going until every agent is done "
              f"or you are blocked on a human; /sdlc:save before you stop.")
    pairs = " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items())
    return f"cd {shlex.quote(str(workspace))} && {pairs} claude --bg{session_flags(root, bus.ORCHESTRATOR, fleet)} {shlex.quote(prompt)}"


PUBLISH_REMOTES = ("github", "upstream")


def publish_remote(root: Path, agent: dict) -> tuple[str, str] | None:
    """(name, url) of the real remote a path clone was given, else None."""
    repo = repo_dir(root, agent)
    for name in PUBLISH_REMOTES:
        got = subprocess.run(["git", "-C", str(repo), "remote", "get-url", name], capture_output=True, text=True)
        url = (got.stdout or "").strip()  # a stubbed or failed run has no output
        if got.returncode == 0 and url:
            return name, url
    return None


SDLC_RULES = ("Read(.sdlc/**)", "Write(.sdlc/**)", "Edit(.sdlc/**)")


GATED_RULES = {"push": ("Bash(git push:*)",), "pr": ("Bash(gh pr create:*)",), "merge": ("Bash(gh pr merge:*)",)}


def managed_rules(fleet: dict) -> tuple[list[str], list[str]]:
    """(rules to allow, rules we own that must not stay): a command is pre-approved only while its gate is auto. guard.py still denies a bare force-push."""
    chosen = gates.parse(gates.encode(fleet))
    allowed = [r for g, rules in GATED_RULES.items() if chosen[g] == "auto" for r in rules]
    owned = [r for rules in GATED_RULES.values() for r in rules]
    return list(SDLC_RULES) + allowed, [r for r in owned if r not in allowed]


def folder_rules(workspace: Path) -> list[str]:
    """The agent's own folder, one level above its clone, holds its brief; `//` marks an absolute path in a permission rule."""
    return [f"{tool}(/{workspace.resolve()}/**)" for tool in ("Read", "Edit")]


def replace_if_changed(target: Path, content: str) -> None:
    """Wakes sync concurrently while sessions read: an unchanged file is left alone, a changed one is swapped in whole."""
    if target.exists() and target.read_text() == content:
        return
    handle, staged = tempfile.mkstemp(dir=target.parent, prefix=target.name, suffix=".tmp")
    try:
        with os.fdopen(handle, "w") as out:
            out.write(content)
        os.replace(staged, target)
    finally:
        if os.path.exists(staged):
            os.unlink(staged)


def pin_settings(folder: Path, env: dict, resources: Path, rules: tuple[list[str], list[str]] = ([], [])) -> None:
    """Every session started in this folder, launched or opened by hand, gets the fleet env, no nested worktree, and read access to resources/."""
    target = folder / ".claude" / "settings.local.json"
    target.parent.mkdir(exist_ok=True)
    current = _load(target, {})
    extra = sorted(set(current.get("permissions", {}).get("additionalDirectories", [])) | {str(resources)})
    allow = [r for r in current.get("permissions", {}).get("allow", []) if r not in rules[1] and r not in rules[0]] + rules[0]
    replace_if_changed(target, json.dumps({**current, "env": {**{k: v for k, v in current.get("env", {}).items() if k != "SDLC_GATES"}, **env},
                                  "worktree": {**current.get("worktree", {}), "bgIsolation": "none"},
                                  "permissions": {**current.get("permissions", {}), "additionalDirectories": extra, **({"allow": allow} if allow else {})}}, indent=2) + "\n")


def write_settings(root: Path, agent: dict, fleet: dict) -> None:
    """Pin the agent's workspace in the clone's own .claude/settings.local.json so any session opened there, not only a launched one, is isolated."""
    repo = repo_dir(root, agent)
    if not repo.exists():
        return
    allowed, owned = managed_rules(fleet)
    pin_settings(repo, agent_env(root, agent, fleet), shared_dir(root), (allowed + folder_rules(root / agent["name"]), owned))
    exclude_from_git(repo)  # .sdlc/ is session files, never work that keeps a clone alive
    exclude = exclude_file(repo)
    if exclude.parent.exists() and ".claude/settings.local.json" not in (exclude.read_text() if exclude.exists() else ""):
        exclude.write_text((exclude.read_text() if exclude.exists() else "").rstrip("\n") + "\n.claude/settings.local.json\n")


SHARED_README = ("# Resources for this epic\n\nDrop design docs, specs, contracts, meeting notes and external references here. The orchestrator "
                 "reads them to split the epic into agents and keeps them current; every agent reads them before deciding anything. Only the "
                 "orchestrator and the human write here; an agent asks the orchestrator over the bus.\n")


ROOT_GITIGNORE = "# the fleet root versions its definition and resources, never the agent clones\n/*/\n!/resources/\n!/.sdlc/\n/.sdlc/*\n!/.sdlc/fleet.json\n"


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
    fleet = read_definition(fleet_path, new=True)  # before anything is written: a mistake changes nothing
    (root / ".sdlc").mkdir(exist_ok=True)
    target = root / ".sdlc" / "fleet.json"
    if fleet_path.resolve() != target.resolve():
        if target.exists() and target.read_text() != fleet_path.read_text():
            shutil.copy(target, target.with_name(f"fleet.{int(time.time())}.json"))  # a re-run never loses the edited definition
        shutil.copy(fleet_path, target)
    seeded = seed_shared(root, fleet, fleet_path.resolve().parent)
    report = {a["name"]: prepare(root, a, fleet) for a in fleet["agents"]}
    new = [str(trust_folder(repo_dir(root, a))) for a in fleet["agents"] if report[a["name"]].startswith("cloned")]
    trust = list(dict.fromkeys(new)) + [str(root / bus.ORCHESTRATOR), str(shared_dir(root))]  # --add-dir refuses an untrusted folder
    return {"root": str(root), "agents": report, "resources": {"path": str(shared_dir(root)), "seeded": seeded},
            "trust_fleet": f"cd {shlex.quote(str(root))} && claude",  # one command first: Claude Code looks up the folder tree for a trusted ancestor
            "trust_once": [f"cd {shlex.quote(p)} && claude" for p in trust]}


def prepare(root: Path, agent: dict, fleet: dict) -> str:
    (root / agent["name"]).mkdir(exist_ok=True)
    (root / agent["name"] / "BRIEF.md").write_text(f"# {agent['name']}\n\n{agent.get('brief', '')}\n")
    if agent["name"] in _load(reaped_file(root), {}) and not repo_dir(root, agent).exists():
        return "cleaned"
    try:
        outcome = clone(root, agent, fleet.get("base", "main"), fleet.get("workspace", "worktree"))
        write_settings(root, agent, fleet)
        if outcome == "cloned":
            for folder in (repo_dir(root, agent), store_dir(root, agent)):  # a reference clone does not share its store's trust
                trust.mark_new(root, fleet, folder)
            failed = [f"{k}: {v}" for k, v in provide_all(root, repo_dir(root, agent)).items() if v.startswith("failed")]
            return f"cloned; deps {'; '.join(failed)}" if failed else outcome
        return outcome
    except subprocess.CalledProcessError as e:
        return f"clone failed: {e}"


def launch(root: Path, args: list[str]) -> int:
    fleet = load_fleet(root)
    if "--run" in args and args[0] in held(root):
        return refuse_held(args[0])
    if "--run" in args and (full := refusal(root)):
        print(full)
        return 2
    if args[0] == bus.ORCHESTRATOR:
        command = orchestrator_command(root, fleet)
    else:
        agent = next(a for a in fleet["agents"] if a["name"] == args[0])
        command = launch_command(root, agent, fleet)
        untrusted = "--run" in args and trust.refusal(root, repo_dir(root, agent))
        if untrusted:
            print(f"{args[0]} {untrusted}", file=sys.stderr)
            return 3
    print(command)
    if "--run" not in args:
        return 0
    return start_one(root, args[0], command)


def start_one(root: Path, name: str, command: str) -> int:
    with step(root) as mine:
        if not mine:
            print(f"{BUSY}; nothing was started. Run it again when that one ends.")
            return 5
        if running := refuse_second(root, name):
            print(running)
            return 4
        code = start(root, name, command)
        if code == 0:
            record_started(root, name)
        return code
