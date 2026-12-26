"""Fleet orchestration: launching ready waves, waking waiting agents, base moves, the merge watcher and broadcasts."""
from __future__ import annotations

import bus
import fleet_wakes
import gates
import merges
import trust
import os
import subprocess
import sys
from pathlib import Path

from fleet_clean import prune
from fleet_delivery import ending, overdue, post
from fleet_manual import wake, wake_active, wake_unread  # noqa: F401  (fleet re-exports them)
from fleet_disk import refusal
from fleet_refusals import refusal_file, refused_launch, tell_untrusted, untrusted_agents  # noqa: F401  (fleet re-exports them)
from fleet_core import _load, _store, active, launched_file, load_fleet, parked, repo_dir, waves
from fleet_single import BUSY, LAUNCH_GRACE, held_step, is_lost, one_each, recently_launched, record_started, refuse_second, start, turn  # noqa: F401
from fleet_state import landed, pr_merged
from fleet_wakes import Reason, agent_head, dependency_prs, keys_of
from fleet_launch import launch_command, orchestrator_command, sync
from fleet_sessions import WAKEABLE, listing_or_none, session_state, wake_now


LS_REMOTE_LIMIT = 30  # seconds: a command that never answers would stop the watcher without a word


def launch_new(root: Path, ready: list[str], *, run: bool) -> list[str]:
    """Launch READY agents not launched before; the launched set lives in orchestrator/launched.json."""
    with turn(root, run) as mine:
        return start_ready(root, ready, run=run) if mine else []


def start_ready(root: Path, ready: list[str], *, run: bool) -> list[str]:
    fleet, path = load_fleet(root), launched_file(root)
    launched = set(_load(path, []))
    by_name = {a["name"]: a for a in fleet["agents"]}
    skip = parked(root)
    lost = {n for n in ready if n in launched and n in by_name and is_lost(root, by_name[n])}
    started = [name for name in ready if (name not in launched or name in lost) and name not in skip]
    ran = []
    if run:
        asked = fleet_wakes.gated(root, "launch")  # read now: a gate change applies at once
        fleet_wakes.hold_back(root, "launch", started if asked else [])
        if asked:
            return []
    if run and refused_launch(root, started):
        return []
    for name in started:
        agent = next(a for a in fleet["agents"] if a["name"] == name)
        command = launch_command(root, agent, fleet)
        untrusted = run and trust.refusal(root, repo_dir(root, agent))
        if untrusted:
            print(f"{name} {untrusted}", file=sys.stderr)
        elif run and (running := refuse_second(root, name)):
            print(running, file=sys.stderr)
        elif run and not fleet_wakes.gated(root, "launch") and start(root, name, command) == 0:
            record_started(root, name)  # now: a step that dies later must not leave a session nobody knows of
            ran.append(name)
    _store(path, sorted(set(_load(path, [])) | set(ran)))  # written even when empty; a running session was recorded above
    if run and fleet_wakes.gated(root, "launch"):  # set while this loop ran: the rest are held, and listed
        fleet_wakes.hold_back(root, "launch", [n for n in started if n not in ran])
    return ran if run else started


def wake_reasons(root: Path, entry: dict) -> list[str]:
    name, reasons = entry["name"], []
    if fleet_wakes.unread_key(root, name):
        reasons.append(Reason("you have unread fleet messages", fleet_wakes.unread_key(root, name)))
    gate = entry.get("gate")
    if gate and gates.current_of(load_fleet(root))[gate] == "auto":
        reasons.append(Reason(f"the {gate} gate is auto now: retry what it refused", f"gate:{gate}:{agent_head(root, name)}"))
    elif (entry["status"] == "blocked" or entry["status"] == "waiting" and entry.get("who") != "owner") and not gate and not entry["cannot_land_until"] and (prs := dependency_prs(root, name)):
        # nothing left to wait on reads the same as never having had a dependency: prs tells them apart
        reasons.append(Reason(f"your merge dependencies landed ({prs}): /sdlc:rebase, /sdlc:check, then follow the merge rule in your brief", f"deps:{prs}"))
    if entry["status"] == "pr-open" and landed(root, name):
        reasons.append(Reason("your branch is on the base now: /sdlc:load and save **Status**: done", f"landed:{entry.get('pr')}"))
    return reasons


def answer(root: Path, name: str, state: str, reasons: list, text: str, *, run: bool, waiting: dict | None) -> bool:
    """Deliver the reasons and wake for them. `waiting` is a dict when the wake gate holds: what would have been woken
    goes there instead. A live session that would not be restarted yet is not held back: the message reaches it."""
    if run and state == "idle":
        post(root, name, reasons)
    if not reasons or state not in WAKEABLE:
        return False
    if waiting is None:
        return not fleet_wakes.gated(root, "wake") and wake_now(root, name, text, keys_of(reasons)) if run else True
    if state == "stopped" or overdue(root, name):
        waiting[name] = keys_of(reasons)
    return False


def wake_waiting(root: Path, current: dict, *, run: bool) -> tuple[list[str], list[str]]:
    """Wake idle agents with unread messages, a landed merge dependency, a landed branch, or a session that stopped mid-brief."""
    woken, stalled, gone, waiting = [], [], parked(root), {} if run and fleet_wakes.gated(root, "wake") else None
    for entry in (e for e in current["running"] if e["name"] not in gone):
        name, reasons = entry["name"], wake_reasons(root, entry)
        state = session_state(root, name)
        if entry["status"] == "in-progress" and not reasons and state in WAKEABLE:
            reasons.append(Reason("your session stopped with **Status**: in-progress: /sdlc:load and resume, or save **Status**: waiting:<who> or blocked with the reason",
                                  f"stalled:{agent_head(root, name)}"))
            stalled.append(name)
        text = "Fleet orchestrator: " + "; ".join(reasons) + ". " + ending(reasons)
        if answer(root, name, state, reasons, text, run=run, waiting=waiting):
            woken.append(name)
    for name in (n for n in current.get("done", []) if n not in gone):
        reasons = fleet_wakes.done_reasons(root, name)
        text = "Fleet orchestrator: " + "; ".join(reasons) + "."
        if answer(root, name, session_state(root, name), reasons, text, run=run, waiting=waiting):
            woken.append(name)
    if waiting is not None and (key := fleet_wakes.unread_key(root, bus.ORCHESTRATOR)):
        state = session_state(root, bus.ORCHESTRATOR)
        if state == "stopped" or (state == "idle" and overdue(root, bus.ORCHESTRATOR)):
            waiting[bus.ORCHESTRATOR] = [key]
    if run and (waiting is None or listing_or_none() is not None):  # an unreadable list says nothing about who waits
        fleet_wakes.hold_wakes(root, waiting or {})
    return woken, stalled


def base_sha(root: Path, fleet: dict) -> str | None:
    """The base branch's tip as the origin sees it, read from any clone that exists."""
    for agent in fleet["agents"]:
        repo = repo_dir(root, agent)
        if repo.exists():
            try:
                out = subprocess.run(["git", "ls-remote", "origin", fleet.get("base", "main")], cwd=repo, capture_output=True, text=True,
                                     timeout=LS_REMOTE_LIMIT)
            except subprocess.TimeoutExpired:
                return None  # the other clones would ask the same origin and wait as long
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.split()[0]
    return None


def base_moved(root: Path, fleet: dict, *, run: bool) -> str | None:
    """When the base advanced (a PR merged), tell every agent without waking any: each reads it at its next command or turn
    end. Only an open PR that lacks the new base is woken, by order_rebase."""
    marker, now = root / bus.ORCHESTRATOR / "base.sha", base_sha(root, fleet)
    before = marker.read_text().strip() if marker.exists() else None
    if now is None or now == before:
        return None
    if not run:
        return now  # recording it here would leave the next real step no move to broadcast
    marker.parent.mkdir(exist_ok=True)
    marker.write_text(now)
    if before is not None:
        bus.send((root, bus.ORCHESTRATOR), "all", f"base {fleet.get('base', 'main')} moved to {now[:12]}. "
                 "For information: act only on a rebase order addressed to you (/sdlc:rebase).", quiet=True)
    return now


def log_merges(root: Path, done: list[str]) -> None:
    try:
        merges.sweep(root, done)
    except Exception:  # telemetry must never cost the fleet its step
        pass


def orchestrate(root: Path, *, run: bool, read: bool = True) -> dict:
    """One orchestration step, one at a time: a second one waits, and then says it was held."""
    if run:
        log_merges(root, [])  # outside the lock: it may wait on GitHub, starts nothing, and has its own lock; before any prune
    with turn(root, run) as mine:
        return one_step(root, run=run, read=read) if mine else held_step(root)


def one_step(root: Path, *, run: bool, read: bool) -> dict:
    """Launch the new READY wave, wake agents that are waited on, report the inbox and what to do next."""
    if run:
        sync(root)
        one_each(root)  # before prune, which would remove a copy without a word
    fleet, current = load_fleet(root), waves(root)
    moved = base_moved(root, fleet, run=run)
    started = launch_new(root, current["ready"], run=run)
    untrusted = untrusted_agents(root, current["ready"], run=run)
    woken, stalled = wake_waiting(root, current, run=run)
    finished = len(current["done"]) == len(fleet["agents"])
    if run and not finished:
        start_watch(root)  # every step replaces a dead watcher
    behind = behind_base(root, current) if run else []
    ordered = order_rebase(root, behind, base_sha(root, fleet), run=run)
    may_prune = run and gates.current_of(load_fleet(root))["cleanup"] == "auto"  # read now: a gate change applies at once
    pruned = prune(root, finished=False, run=may_prune)  # stray copies only: finished sessions stay listed until `prune --done`
    from fleet_reap import reap  # here: fleet_reap needs pr_merged from this module
    reaped = reap(root, run=run, finished=finished)
    refused = {"launch_refused": refusal_file(root).read_text()} if run and refusal_file(root).exists() else {}
    mine = run and read and os.environ.get("SDLC_AGENT_NAME") == bus.ORCHESTRATOR  # only its session sees what it marks read
    return {**current, **refused, "held_back": fleet_wakes.held_commands(root) if run else [], "launched_now": started, "untrusted": untrusted, "woken": woken, "stalled": stalled, "base_moved_to": moved, "behind_base": behind, "rebase_ordered": ordered, **pruned, "cleanup": reaped, "messages": (bus.inbox if mine else bus.pending)(root, bus.ORCHESTRATOR), "epic_done": finished,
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
            bus.send((root, bus.ORCHESTRATOR), entry["name"], f"Your PR branch lacks base {tip[:12]}: /sdlc:rebase (a pushed branch merges the base in: never rebase a pushed branch), /sdlc:check "
                                                         "(a merge is denied until a check ran against that base), push normally, /sdlc:save pr-open, then tell the orchestrator on the bus.")
            sent.write_text(tip)
        if not fleet_wakes.gated(root, "wake") and wake_now(root, entry["name"], "Fleet: new message, act on it, then /sdlc:save.", [f"behind:{tip}"]):  # a busy or absent agent is woken again next step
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
    with turn(root, run) as mine:
        return bring_up(root, run=run) if mine else {"orchestrator": "step_held", "reason": f"{BUSY}; nothing was started"}


def bring_up(root: Path, *, run: bool) -> dict:
    if run:
        sync(root)
        start_watch(root)
    state = session_state(root, bus.ORCHESTRATOR)
    if state == "busy":
        return {"orchestrator": "busy"}
    if state == "absent":
        if run and (full := refusal(root)):
            return {"orchestrator": "refused", "reason": full}
        command = orchestrator_command(root, load_fleet(root))
        if run and (running := refuse_second(root, bus.ORCHESTRATOR)):
            return {"orchestrator": "refused", "reason": running}
        if run and start(root, bus.ORCHESTRATOR, command) == 0:
            record_started(root, bus.ORCHESTRATOR)
        return {"orchestrator": "launched" if run else "absent", "command": command}
    text = "Fleet: run fleet.py orchestrate --run, continue /sdlc:orchestrate."
    return {"orchestrator": state, "woken": wake_now(root, bus.ORCHESTRATOR, text) if run else None}


def fanout(root: Path, text: str, *, run: bool) -> dict:
    """Broadcast from the orchestrator identity, then wake every idle agent so nobody waits."""
    if run:
        bus.send((root, bus.ORCHESTRATOR), "all", text)
    woken = []
    for name in active(root):
        text = "Fleet: new broadcast, act on the message shown to you. Save only if your status changed."
        if session_state(root, name) in WAKEABLE and (wake_unread(root, name, text) if run else True):
            woken.append(name)
    return {"sent_to": "all", "woken": woken}
