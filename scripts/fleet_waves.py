"""Fleet orchestration: launching ready waves, waking waiting agents, base moves, the merge watcher and broadcasts."""
from __future__ import annotations

import bus
import gates
import merges
import trust
import os
import subprocess
import sys
import time
from pathlib import Path

from fleet_clean import prune
from fleet_core import _load, _store, active, held, launched_file, load_fleet, parked, read_status, refuse_held, repo_dir, retired, waves
from fleet_launch import launch_command, orchestrator_command, sync
from fleet_sessions import RECOVERABLE, WAKEABLE, listed_sessions, session_name, session_state, wake_command, wake_now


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
        agent = next(a for a in fleet["agents"] if a["name"] == name)
        command = launch_command(root, agent, fleet)
        untrusted = run and trust.refusal(repo_dir(root, agent))
        if untrusted:
            print(f"{name} {untrusted}", file=sys.stderr)
        elif run and subprocess.run(command, shell=True, check=False).returncode == 0:
            ran.append(name)
    _store(path, sorted(launched | set(ran)))
    if ran:
        stamps = root / bus.ORCHESTRATOR / "launched_at.json"
        _store(stamps, {**_load(stamps, {}), **{n: time.time() for n in ran}})
    return ran if run else started


def untrusted_agents(root: Path, ready: list[str], *, run: bool) -> list[str]:
    """READY agents whose folder Claude Code would refuse; the owner hears about each folder once, since nobody reads the watcher's stderr."""
    by_name, skip = {a["name"]: a for a in load_fleet(root)["agents"]}, parked(root)
    found = {n: trust.refusal(repo_dir(root, by_name[n])) for n in ready if n in by_name and n not in skip}
    refused = {n: why for n, why in found.items() if why}
    if run:
        tell_untrusted(root, refused)
    return list(refused)


def tell_untrusted(root: Path, refused: dict[str, str]) -> None:
    from fleet_watch import tell_owner  # fleet_watch imports this module
    path = root / bus.ORCHESTRATOR / "untrusted.json"
    told = _load(path, [])
    folders = {n: str(repo_dir(root, a)) for a in load_fleet(root)["agents"] for n in [a["name"]] if n in refused}
    for name, why in refused.items():
        if folders[name] not in told:
            tell_owner(root, f"{name} {why}")
    if refused or told:
        path.parent.mkdir(exist_ok=True)
        _store(path, sorted(folders.values()))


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
    gate = entry.get("gate")
    if gate and gates.current_of(load_fleet(root))[gate] == "auto":
        reasons.append(f"the {gate} gate is auto now: retry what it refused")
    elif entry["status"] == "blocked" and not gate and not entry["cannot_land_until"]:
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


def log_merges(root: Path, done: list[str]) -> None:
    try:
        merges.sweep(root, done)
    except Exception:  # telemetry must never cost the fleet its step
        pass


def orchestrate(root: Path, *, run: bool) -> dict:
    """One orchestration step: launch the new READY wave, wake agents that are waited on, report the inbox and what to do next."""
    if run:
        sync(root)
    fleet, current = load_fleet(root), waves(root)
    moved = base_moved(root, fleet, run=run)
    started = launch_new(root, current["ready"], run=run)
    untrusted = untrusted_agents(root, current["ready"], run=run)
    woken, stalled = wake_waiting(root, current, run=run)
    finished = len(current["done"]) == len(fleet["agents"])
    if run and not finished:
        start_watch(root)  # every step replaces a dead watcher
    if run:
        log_merges(root, current["done"])  # before prune: a removed clone can no longer be asked
    behind = behind_base(root, current) if run else []
    ordered = order_rebase(root, behind, base_sha(root, fleet), run=run)
    pruned = prune(root, finished=finished, run=run)  # copies always; finished agents' sessions once the epic is done
    return {**current, "launched_now": started, "untrusted": untrusted, "woken": woken, "stalled": stalled, "base_moved_to": moved, "behind_base": behind, "rebase_ordered": ordered, **pruned, "messages": bus.inbox(root, bus.ORCHESTRATOR), "epic_done": finished,
            "next": "all agents done: wrap the epic" if finished else "end your turn; status hooks and messages wake you"}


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
            bus.send((root, bus.ORCHESTRATOR), entry["name"], f"Your PR branch lacks base {tip[:12]}: /sdlc:rebase, /sdlc:check (a merge is denied until a check ran against that base), push with "
                                                         "git push --force-with-lease=<branch>:<sha> (on its own, your branch only), /sdlc:save pr-open, then tell the orchestrator on the bus.")
            sent.write_text(tip)
        if wake_now(root, entry["name"], "Fleet: new message, act on it, then /sdlc:save."):  # a busy or absent agent is woken again next step
            marker.write_text(tip)
            ordered.append(entry["name"])
    return ordered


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
    proc = subprocess.Popen([sys.executable, str(Path(__file__).with_name("fleet.py")), "watch"], cwd=root, start_new_session=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pid_file.write_text(str(proc.pid))


def up(root: Path, *, run: bool) -> dict:
    """Make sure the orchestrator session exists and is awake: launch it when absent, wake it when idle, leave it when busy;
    and keep the merge watcher running."""
    if run:
        sync(root)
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
    if "--run" in args:
        sync(root)
    command = wake_command(root, args[0], text)
    print(command or f"no session found named {session_name(root, args[0])}; launch it first")
    if "--run" in args and command:
        return 0 if wake_now(root, args[0], text) else 1
    return 0 if command else 1
