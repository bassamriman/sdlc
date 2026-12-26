#!/usr/bin/env python3
"""Multi-repo fleet: one workspace and one named Claude session per agent. Waves come from the dependency graph plus
each workspace's saved context; status is computed, never messaged. CLI: init <fleet.json> [--root <dir>] | status [--owner] | waves |
launch <agent|orchestrator> [--run] | relaunch <agent> [--run] | reset <agent> [--run] | rename <agent|orchestrator> [--run] |
retire <agent> [--delete-clone] [--run] | watch | ide <agent> | up [--run] | fanout <text> [--run] | wake <agent> [text] [--force-restart] [--run] | pause <agent> | resume <agent> | agents | view [--run] | trust [--check|--run] | prune [--done] [--run] | orchestrate [--run] [--wait <seconds>] | du [--json] | cleanup [--run] | sweep [--days n] | deps [--run] | land <PR url> | ask <question> --a .. --b .. --recommend a --meanwhile .. --unanswered .. | answer "1 a, 3 b" [--said <the owner's words>] | standing [status|once|run|plist] | sync | plugin [--update [--run]]."""
from __future__ import annotations

import json
import os
import re
import shutil  # noqa: F401  (tests patch fleet.shutil)
import subprocess  # noqa: F401  (tests patch fleet.subprocess)
import sys
import time  # noqa: F401  (tests patch fleet.time)
from pathlib import Path

import bus  # noqa: F401
import caller
import decisions
import gates  # noqa: F401
import plugin_update
import trust
import fleet_standing
from fleet_core import (  # noqa: F401
    EXISTS, PERMISSION_MODES, PR_URL, RUNNING, SHARED, STARTED, _load, _merged_marker, _store, active, agent_env, classify, deps,
    find_root, gh_out, held, held_file, known_agent, launched_file, load_fleet, merged_on_github, model_flags, parked, pr_is_open,
    pr_merged_by_branch, pr_merged_by_url, read_status, refuse_held, repo_dir, retired, retired_file, sessions_file, shared_dir,
    shared_flag, waves,
)
from fleet_sessions import (  # noqa: F401
    STUCK_SECONDS, WAKEABLE, alive, is_duplicate, jobs_dir, lacks_job_record, listed_sessions, quiet_seconds, row_of,
    session_cwd, session_flags, session_id, session_name, session_row, session_state, stop_and_wait, wake_command, wake_now,
)
from fleet_clean import (  # noqa: F401
    CLEAN_DEFAULT, clean_clone, clean_names, clean_retired, holds_work, human, leftovers, prune, prune_victims, tree_bytes,
)
from fleet_launch import (  # noqa: F401
    GATED_RULES, PUBLISH_REMOTES, ROOT_GITIGNORE, SDLC_RULES, SHARED_README, add_publish_remote, clone, init, launch,
    launch_command, managed_rules, merge_rule, orchestrator_command, pin_orchestrator, pin_settings, prepare, publish_remote,
    seed_shared, start_contract, sync, write_settings,
)
from fleet_waves import (  # noqa: F401
    LAUNCH_GRACE, base_moved, base_sha, behind_base, contains_base, fanout, is_lost, landed, launch_new, orchestrate,
    order_rebase, pr_merged, recently_launched, tell_untrusted, untrusted_agents, start_watch, up, wake, wake_active, wake_reasons, wake_waiting, watcher_alive,
)
from fleet_watch import (  # noqa: F401
    STALL_SECONDS, WATCH_INTERVAL, log_watch_error, stall_alarms, tell_owner, watch, watch_signature, watch_step, watch_tick,
)
from fleet_delivery import ring_all
from fleet_single import one_each  # noqa: F401
from fleet_deps import sync_deps  # noqa: F401
from fleet_disk import du, log_usage, refusal  # noqa: F401
from fleet_reap import occupied, reap, sweep  # noqa: F401
from fleet_land import land
from fleet_view import (  # noqa: F401
    agent_row, agents_table, ide, session_label, snapshot, status_report, view, wait_for_change,
)
from fleet_lifecycle import (  # noqa: F401
    RENAMED, backup_work, git_out, landed_on, pause, relaunch, rename, rename_run, reset, reset_run, resume, retire, retire_plan,
    retire_run, unpushed, unrenamable,
)


def report(root: Path, cmd: str, args: list[str]) -> dict:
    """The JSON-returning commands, keyed by name."""
    run, text = "--run" in args, " ".join(a for a in args if a != "--run")
    if cmd == "orchestrate" and "--wait" in args:
        return {"changed": wait_for_change(root, float(args[args.index("--wait") + 1]))}
    table = {"fanout-wake": lambda: wake_active(root, run=run), "up": lambda: up(root, run=run), "fanout": lambda: fanout(root, text, run=run), "prune": lambda: prune(root, finished="--done" in args, run=run),
             "orchestrate": lambda: orchestrate(root, run=run), "sync": lambda: sync(root), "waves": lambda: waves(root)}
    result = table.get(cmd, lambda: status_report(root))()
    if run and cmd in ("fanout", "orchestrate") and (lines := ring_all(root)):
        result["ring"] = lines  # only here: the watcher calls orchestrate() itself and has no session to send with
    return result


def du_report(root: Path, args: list[str], run: bool) -> dict:
    print("measuring, this may take a minute", file=sys.stderr, flush=True)
    log_usage(root)
    return du(root)


def cleanup_report(root: Path, args: list[str], run: bool) -> dict:
    return reap(root, run=run, finished=len(waves(root)["done"]) == len(load_fleet(root)["agents"]))


def sweep_report(root: Path, args: list[str], run: bool) -> dict:
    given = args[args.index("--days") + 1:][:1] if "--days" in args else []
    days = int(given[0]) if given and given[0].isdigit() else 14
    return {"stale": sweep(root.parent, days=days), "note": "nothing is deleted; fleet.py retire <agent> --delete-clone --run removes one"}


def busy_agents(root: Path) -> frozenset:
    return frozenset(a["name"] for a in load_fleet(root)["agents"] if occupied(root, a["name"], listed_sessions()))


STORAGE = {"du": du_report, "cleanup": cleanup_report, "sweep": sweep_report,
           "deps": lambda root, args, run: sync_deps(root, run=run, busy=busy_agents(root))}


VERBS = frozenset({"init", "status", "waves", "launch", "relaunch", "reset", "rename", "retire", "watch", "ide", "up", "fanout",
                   "fanout-wake", "wake", "pause", "resume", "agents", "view", "trust", "prune", "orchestrate", "du", "cleanup", "sweep",
                   "deps", "land", "standing", "sync", "ask", "answer", "plugin"})


def relaunch_verb(root: Path, args: list[str]) -> int:
    named = [a for a in args if a != "--run"]
    if len(named) != 1 or (named != ["orchestrator"] and not known_agent(root, named)):
        print("usage: fleet.py relaunch <agent> [--run]")
        return 2
    if "--run" not in args:
        print(f"would launch {named[0]} again, as `fleet.py launch {named[0]} --run` does; add --run")
        return 0
    return relaunch(root, named[0])


def owner_status(root: Path) -> int:
    try:
        import fleet_status  # the owner's page is another module's; imported only here, so its absence stops nothing else
    except ModuleNotFoundError as missing:
        if missing.name != "fleet_status":
            raise
        print("status --owner needs scripts/fleet_status.py, which this plugin does not have yet", file=sys.stderr)
        return 2
    fleet_status.write(root)
    print((root / "orchestrator" / "status.md").read_text(), end="")
    return 0


def dispatch(root: Path, cmd: str, args: list[str]) -> int:
    if cmd == "status" and "--owner" in args:
        return owner_status(root)
    if cmd in ("ask", "answer"):
        return decisions.command(root, cmd, args)
    if cmd == "relaunch":
        return relaunch_verb(root, args)
    if cmd == "standing":
        return fleet_standing.cli(root, args)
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
    if cmd == "trust":
        return trust.command(root, args)
    if cmd == "ide":
        return ide(root, args)
    if cmd == "agents":
        print(agents_table(root))
        return 0
    if cmd == "view":
        return view(root, run="--run" in args)
    if cmd in STORAGE:
        found = STORAGE[cmd](root, args, "--run" in args)
        print("\n".join(found["report"]) if "report" in found and "--json" not in args else json.dumps(found, indent=2))
        return 0
    if cmd == "launch":
        return launch(root, args)
    if cmd == "wake":
        return wake(root, args)
    if cmd == "land":
        return land(root, args)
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


def usage(cmd: str) -> int:
    """Every verb, on standard error for a word that is none of them."""
    out = sys.stdout if cmd in ("-h", "--help") else sys.stderr
    print(f"usage: fleet.py {(__doc__ or '').split('CLI:', 1)[-1].strip()}", file=out)
    return 0 if out is sys.stdout else 2


def refused(root: Path | None, cmd: str, args: list[str]) -> bool:
    """Says why this caller may not do it."""
    if why := caller.refusal(root, cmd, args):
        print(why, file=sys.stderr)
    return bool(why)


def main(argv: list[str]) -> int:
    cmd, args = (argv[0] if argv else "status"), argv[1:]
    if cmd not in VERBS:
        return usage(cmd)
    if cmd == "init":
        if not args or args[0] in ("-h", "--help") or args[0].startswith("--"):
            print("usage: fleet.py init <fleet.json> [--root <dir>]")
            return 0 if args and args[0] in ("-h", "--help") else 2
        root_arg = Path(args[args.index("--root") + 1]) if "--root" in args else None
        if refused(root_arg or Path(args[0]).resolve().parent, cmd, args):
            return 2
        print(json.dumps(init(Path(args[0]), root_arg), indent=2))
        return 0
    root = find_root(Path(os.environ.get("SDLC_FLEET_ROOT") or Path.cwd()))
    if cmd == "plugin":  # about the plugin itself, so it needs no fleet
        return 2 if refused(root, cmd, args) else plugin_update.command(root, args)
    if root is None and cmd == "up":
        if refused(None, cmd, args):
            return 2
        # asked before there was a fleet: the folder it now makes is not asked about again
        return dispatch(bootstrap(Path(os.environ.get("SDLC_FLEET_ROOT") or Path.cwd()).resolve(), epic_name(args)), cmd, args)
    if root is None:
        print("no .sdlc/fleet.json found here or above; run: fleet.py init <fleet.json>")
        return 2
    if refused(root, cmd, args):
        return 2
    return dispatch(root, cmd, args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
