"""Fleet lifecycle: pause, resume, retire, reset and rename an agent's session and clone."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import bus
import fleet_shells
import fleet_wakes
from fleet_clean import clean_clone, clean_names, human, tree_bytes
from fleet_core import (
    _load,
    _store,
    held,
    held_file,
    known_agent,
    launched_file,
    load_fleet,
    reaped_file,
    refuse_held,
    repo_dir,
    retired,
    retired_file,
    standing_names,
)
from fleet_launch import launch, write_settings
from fleet_reap import release
from fleet_sessions import (
    alive,
    listed_sessions,
    listing_or_none,
    row_of,
    session_id,
    session_name,
    session_state,
    stop_and_wait,
    stop_named,
    wake_now,
)
from fleet_single import HELD_LIMIT, alone, bounded, reset_refusal, stamp
from fleet_state import agent_saved
from fleet_store import (  # noqa: F401  (fleet.py re-exports git_out and landed_on from here)
    NotSaved,
    at_risk,
    clone,
    failure,
    git_out,
    git_try,
    landed_on,
    refuse_locked,
    refuse_unheld,
    save_branch,
    unpushed,
)


def pause(root: Path, args: list[str]) -> int:
    """`pause <agent>`. A busy session is not killed: it is told on the bus and its stop gate lets it end."""
    if args and args[0] in standing_names(root):
        return pause_standing(root, args[0])
    name = known_agent(root, args)
    if name is None:
        return 2
    _store(held_file(root), sorted(held(root) | {name}))
    if session_state(root, name) == "busy":
        bus.send((root, bus.ORCHESTRATOR), name, "you are paused: finish the step in hand, /sdlc:save and end your turn.")
    print(f"{name} is paused")
    return 0


def pause_standing(root: Path, name: str) -> int:
    """A standing session has no bus and nothing to save, so pausing stops it."""
    _store(held_file(root), sorted(held(root) | {name}))
    stop_named(root, name)
    print(f"{name} is paused")
    return 0


def resume(root: Path, args: list[str]) -> int:
    name = args[0] if args and args[0] in standing_names(root) else known_agent(root, args)
    if name is None:
        return 2
    _store(held_file(root), sorted(held(root) - {name}))
    print(f"{name} is resumed; the next orchestrate --run may wake or launch it")
    return 0


def retire_plan(root: Path, agent: dict, args: list[str], listing: list[dict] | None = None) -> dict:
    repo, sid = repo_dir(root, agent), session_id(root, agent["name"], listing)
    lost = unpushed(repo, load_fleet(root).get("base")) if repo.exists() and "--delete-clone" in args else []
    keep = "--delete-clone" not in args or bool(lost)
    size = clean_clone(repo, clean_names(root), run=False) if keep else {"freed_bytes": tree_bytes(repo.parent) if repo.exists() else 0}
    return {"agent": agent["name"], "session": sid[:8] if sid else None, "delete": "--delete-clone" in args, "force": "--force" in args, "clone": "kept" if keep else str(repo), "unpushed": lost,
            "freed_bytes": size["freed_bytes"], "freed": human(size["freed_bytes"]), "clean": clean_names(root) if keep else []}


def keep_reasons(root: Path, agent: dict, listing: list[dict] | None = None, *, forced: bool = False) -> list[str]:
    """Why this agent's session still has something to do. A self-retiring agent is busy by definition. `forced` leaves
    only what stopping it would cut off."""
    name = agent["name"]
    saved, unread = agent_saved(root, agent), 0 if forced else bus.unread_count(root, name)
    reasons = [] if forced or saved.startswith("done") else [f"its saved status is {saved!r}, not done"]
    if unread:
        reasons.append(f"it has {unread} unread message(s)")
    if os.environ.get("SDLC_AGENT_NAME") != name and (state := session_state(root, name, listing)) in ("busy", "waiting"):
        reasons.append("it is busy" if state == "busy" else "it is waiting on a human")
    return reasons


def retire_run(root: Path, plan: dict) -> str | None:
    """End the session's process and its shells, give up the folder, record it; the session itself stays listed (only
    `prune --done` removes it). Why the folder was kept and the agent not marked retired, else None. A session that retires
    itself is stopped last, after everything is recorded."""
    name = plan["agent"]
    own = os.environ.get("SDLC_AGENT_NAME") == name
    found = fleet_shells.of_agent(root, name) if plan["session"] else None
    stopped = own or not plan["session"] or stop_and_wait(root, name)
    if not stopped and (plan["delete"] or plan["force"]):
        return "its process did not stop"
    early = not own or plan["clone"] != "kept"  # before a folder goes: a shell still writing would lose what it wrote
    if found is not None and early:
        plan["shells"] = fleet_shells.report(found) if stopped else "its process did not stop, so its shells were left"
    fleet = load_fleet(root)
    agent = next(a for a in fleet["agents"] if a["name"] == name)
    repo = repo_dir(root, agent)
    if plan["clone"] != "kept" and repo.exists() and (late := unpushed(repo, fleet.get("base", "main"))):
        return f"work appeared while it stopped: {'; '.join(late[:3])}"
    if why := release(root, plan, agent):
        return why
    _store(retired_file(root), sorted(retired(root) | {name}))
    if found is not None and not early:  # it is alive: a refusal above must leave it its shells
        plan["shells"] = fleet_shells.report(found)
    if plan["session"] and own:
        later = f"sleep 20; claude stop {plan['session']}"  # let this turn end first
        subprocess.Popen(["sh", "-c", later], cwd=root, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return None


@alone("nothing was retired")
def retire(root: Path, args: list[str]) -> int:
    """`retire <agent> [--force] [--delete-clone] [--run]`: end a done agent's session, which stays listed and marked retired.
    Refused, unless --force, while it has unread messages, is busy, or has not itself saved done. The clone stays unless
    --delete-clone, which keeps it while anything is unpushed, and which --force does not let remove a folder a session is
    at work in; the fleet.json record stays for dependents."""
    name = known_agent(root, args)
    if name is None:
        return 2
    agent = next(a for a in load_fleet(root)["agents"] if a["name"] == name)
    listing = None
    if "--delete-clone" in args and "--run" in args and (listing := listing_or_none()) is None:  # also with --force
        print(f"{name} is not retired: the sessions could not be listed (claude agents); nothing was changed")
        return 2
    forced = "--force" in args
    reasons = [] if forced and "--delete-clone" not in args else keep_reasons(root, agent, listing, forced=forced)
    if reasons:
        print(f"{name} is not retired: {'; '.join(reasons)}." + ("" if forced else " Pass --force to retire it anyway."))
        return 2
    plan = retire_plan(root, agent, args, listing)
    if "--run" in args and (why := retire_run(root, plan)):
        print(json.dumps({"not_retired": {**plan, "clone": "kept", "freed_bytes": 0, "freed": human(0), "kept_because": why}}, indent=2))
        return 1
    print(json.dumps({("retired" if "--run" in args else "would_retire"): plan}, indent=2))
    return 0


def backup_work(repo: Path, name: str, also: str) -> str | None:
    """Commit everything on a local backup branch, so a reset never loses work; None when there was nothing to keep. NotSaved
    when that cannot be confirmed, or the agent branch `also` holds more. Stashes stay in the clone a reset keeps."""
    unknown, _, lost = at_risk(repo, None)
    if unknown:
        raise NotSaved(unknown[0])
    refuse_locked(repo)
    if not lost:
        refuse_unheld(repo, also, "HEAD")
        return None
    branch = f"backup/{name}-{time.strftime('%Y%m%d-%H%M%S')}"
    save_branch(repo, branch, f"backup of {name} before fleet reset", also)
    return branch


def pause_for(root: Path, name: str, why: str, work: str) -> None:
    _store(held_file(root), sorted(held(root) | {name}))  # no step may resume the old session in a half-reset tree
    raise SystemExit(f"{name}: {why}, so it was not relaunched and is paused; its work is on {work}")


def reset_run(root: Path, agent: dict, fleet: dict) -> str | None:
    repo, name = repo_dir(root, agent), agent["name"]
    if refused := reset_refusal(root, name):
        raise SystemExit(f"{refused}; nothing was reset")
    if not repo.exists():
        try:
            clone(root, agent, fleet.get("base", "main"), fleet.get("workspace", "worktree"))
        except subprocess.CalledProcessError as e:
            raise SystemExit(f"{name}: could not recreate the workspace, nothing was reset: {e}")
    # before anything is stopped: a stale base is no reset. A folder git cannot answer for is refused by the backup below
    if git_try(repo, "rev-parse", "HEAD")[0] and (why := failure(["git", "-C", str(repo), "fetch", "-q", "origin"], HELD_LIMIT)):
        raise SystemExit(f"{name}: the base could not be fetched, nothing was reset: {why}")
    sid = session_id(root, name)
    if sid and not stop_and_wait(root, name):  # before the tree is touched: a session still runs in it
        raise SystemExit(f"{name}: its process did not stop; nothing was reset")
    try:
        kept = backup_work(repo, name, agent["branch"])
    except NotSaved as e:
        raise SystemExit(f"{name}: its work could not be backed up, nothing was reset: {e}") from e
    # only now that the work is on the backup branch; a removal of a session that is gone already is no failure
    if sid and (why := failure(["claude", "rm", sid[:8]], HELD_LIMIT)) and ((listing := listing_or_none()) is None or row_of(listing, sid)):
        pause_for(root, name, f"`claude rm` failed ({why})", kept or agent["branch"])
    _store(reaped_file(root), {k: v for k, v in _load(reaped_file(root), {}).items() if k != name})
    if why := failure(["git", "-C", str(repo), "switch", "-f", "-C", agent["branch"], f"origin/{fleet.get('base', 'main')}"], HELD_LIMIT):
        pause_for(root, name, f"git switch failed ({why})", kept or agent["branch"])
    shutil.rmtree(repo / ".sdlc", ignore_errors=True)
    fleet_wakes.forget(root, name)
    for path in (launched_file(root), retired_file(root)):
        _store(path, [n for n in _load(path, []) if n != name])
    write_settings(root, agent, fleet)
    return kept


def relaunch(root: Path, name: str) -> int:
    """Launch again; launch records it, so the next orchestrate step does not start a second session."""
    return launch(root, [name, "--run"])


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
    bounded(["claude", "rm", sid[:8]])
    stamp(root, name, 0)  # it was listed: the wake below waits for no new session
    after = listed_sessions()
    if not after:  # a bare wake here would lose the name for good; the next wake that can list restores it
        print(f"{name}: removal unconfirmed, claude could not be listed; not woken. When `claude agents` works: fleet.py wake {name} --run")
        return 1
    refused = row_of(after, sid) is not None
    outcome = {"not_renamed": name, "reason": "claude rm refused: the session is still listed"} if refused else {"renamed": name}
    woken = wake_now(root, name, RENAMED)  # a refused removal wakes bare, so the agent is never left stopped
    print(json.dumps({**outcome, "woken": woken}, indent=2))
    return 0 if woken and not refused else 1


@alone("nothing was renamed")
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


@alone("nothing was reset")
def reset(root: Path, args: list[str]) -> int:
    """`reset <agent> [--run]`: stop the session, keep any work on a local backup branch (no backup, no reset), put the clone back on a fresh branch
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
