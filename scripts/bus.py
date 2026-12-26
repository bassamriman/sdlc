#!/usr/bin/env python3
"""Message bus for a fleet: every session appends only to its own outbox (<root>/<name>/outbox.jsonl) and reads its peers'
outboxes read-only, so messaging never needs an exception to workspace isolation. CLI: send <to|all> <text> | inbox [--all] | peek | log (every message in the fleet)."""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

import fleet_standing_config

ORCHESTRATOR = "orchestrator"


def identity() -> tuple[Path, str]:
    """(fleet root, my name): SDLC_AGENT_NAME when the launcher set it, else the workspace basename; neither means the orchestrator."""
    root = Path(os.environ["SDLC_FLEET_ROOT"])
    workspace = os.environ.get("SDLC_AGENT_WORKSPACE")
    return root, os.environ.get("SDLC_AGENT_NAME") or (Path(workspace).name if workspace else ORCHESTRATOR)


def outbox(root: Path, name: str) -> Path:
    return root / name / "outbox.jsonl"


def send(who: tuple[Path, str], to: str, text: str, *, quiet: bool = False, unproven: str = "") -> dict:
    root, me = who
    path = outbox(root, me)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds"), "from": me, "to": to, "text": text}
    if quiet:
        record["quiet"] = True  # delivered like any other, but never a reason to wake or restart its reader
    if unproven:
        record["unproven"] = unproven
    with path.open("a") as f:
        f.write(json.dumps(record) + "\n")
    return record


def _rows(p: Path) -> list:
    out = []
    for line in p.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue  # a concurrent append can leave a partial last line
    return out


def all_messages(root: Path) -> list[dict]:
    """Every message in the fleet; the sender is the folder the outbox lives in, never the field a writer claims."""
    rows = [dict(r, **{"from": p.parent.name}) for p in sorted(root.glob("*/outbox.jsonl")) for r in _rows(p) if isinstance(r, dict) and "ts" in r]
    return sorted(rows, key=lambda r: r["ts"])


def sender(row: dict) -> str:
    return f"{row['from']} (unproven)" if row.get("unproven") else row["from"]


def lines(rows: list[dict]) -> list[str]:
    return [f"[{r['ts']}] {sender(r)} -> {r['to']}: {r['text']}" for r in rows]


def inbox(root: Path, me: str, *, unread_only: bool = True) -> list[dict]:
    """Messages addressed to me or to all, newer than my cursor; reading advances the cursor."""
    cursor = root / me / "inbox.cursor"
    since = cursor.read_text().strip() if cursor.exists() else ""
    mine = [r for r in all_messages(root) if r["from"] != me and r["to"] in (me, "all") and (not unread_only or r["ts"] > since)]
    if mine and unread_only:
        cursor.parent.mkdir(parents=True, exist_ok=True)
        tmp = cursor.with_name(f"inbox.cursor.{os.getpid()}")  # hooks read it concurrently: swap it in whole
        tmp.write_text(mine[-1]["ts"])
        os.replace(tmp, cursor)
    return mine


def pending(root: Path, me: str) -> list[dict]:
    """My unread messages, oldest first, leaving them unread."""
    cursor = root / me / "inbox.cursor"
    since = cursor.read_text().strip() if cursor.exists() else ""
    return [r for r in all_messages(root) if r["from"] != me and r["to"] in (me, "all") and r["ts"] > since]


def unread_count(root: Path, me: str) -> int:
    return len(pending(root, me))


def waking(root: Path, me: str) -> list[dict]:
    return [r for r in pending(root, me) if not r.get("quiet")]


def newest_unread(root: Path, me: str) -> str:
    rows = waking(root, me)
    return rows[-1]["ts"] if rows else ""


def standing(root: Path, name: str) -> bool:
    try:
        return name in fleet_standing_config.names(json.loads((root / ".sdlc" / "fleet.json").read_text()))
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def unread_lines() -> list[str]:
    """My unread messages as lines, newest ten; reading marks them read, so the agent never has to call inbox itself.
    Empty outside a fleet session."""
    if not os.environ.get("SDLC_FLEET_ROOT"):
        return []
    root, me = identity()
    if standing(root, me):
        return []  # a standing agent's session reads untrusted reports and takes no part in the epic
    rows = inbox(root, me, unread_only=True)
    lines = [f"[fleet bus] {sender(r)} -> {r['to']}: {r['text']}" for r in rows[-10:]]
    if len(rows) > 10:
        lines.append(f"[fleet bus] {len(rows) - 10} older unread message(s): bus.py inbox --all")
    return lines


def nudge() -> int:
    """UserPromptSubmit hook: print the unread messages; silent when there are none."""
    for line in unread_lines():
        print(line)
    return 0


def deliver() -> int:
    """PostToolUse(Bash) hook: a busy agent gets no new prompt, so hand it the unread messages mid-turn. A subagent's tool
    call (it carries agent_id) leaves them for the agent itself."""
    event = {} if sys.stdin.isatty() else json.load(sys.stdin)
    lines = [] if event.get("agent_id") else unread_lines()
    if lines:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "\n".join(lines)}}))
    return 0


def show(rows: list[dict]) -> None:
    for line in lines(rows):
        print(line)


def main(argv: list[str]) -> int:
    hooks = {"nudge": nudge, "deliver": deliver}
    if argv and argv[0] in hooks:
        return hooks[argv[0]]()
    root, me = identity()
    cmd = argv[0] if argv else "inbox"
    unproven = ""
    if cmd in ("send", "inbox"):  # they write in a name, or mark its messages read
        import caller  # here: no hook pays for it

        try:
            with caller.waiting(caller.MESSAGE_SECONDS):
                me = caller.name_of(root, lambda: identity()[1], ORCHESTRATOR)
        except caller.Refused as why:
            served = caller.agreed(root) if why.unlisted else ""  # a message is only words: a silent fleet is the greater harm
            if not served:
                print(f"sdlc: `bus.py {cmd}` is refused: {why}", file=sys.stderr)
                return 2
            me, unproven = served, caller.UNANSWERED
    commands = {
        "send": lambda: (print(json.dumps(sent(root, me, argv, unproven), indent=2)), ring_recipient(root, me, argv[1]), wake_recipient(argv[1])) if len(argv) >= 3 else None,
        "peek": lambda: print(unread_count(root, me)),
        "log": lambda: show(all_messages(root)),
        "inbox": lambda: show(inbox(root, me, unread_only="--all" not in argv)),
    }
    if cmd not in commands or (cmd == "send" and len(argv) < 3):
        return usage(cmd)
    commands[cmd]()
    return 0


def cleaned_advice(name: str) -> str:
    return f"[fleet bus] {name}'s worktree was cleaned away, so it will not read this; `fleet.py reset {name} --run` recreates it and relaunches the agent."


def ring_recipient(root: Path, me: str, to: str) -> None:
    """Every live idle recipient is reached by this session's SendMessage; the detached wake then holds off for the grace time."""
    if to == me:
        return
    try:
        import fleet_delivery
        import fleet_state
        import fleet_wakes

        if to == "all":
            if lines := fleet_delivery.ring_all(root, me):
                print("\n".join(lines))
            return

        if fleet_state.is_cleaned(root, to):
            print(cleaned_advice(to))
        if line := fleet_wakes.ring(root, to):
            print(line)
    except Exception as exc:  # the message is on disk and the fleet wake still runs
        print(f"sdlc: could not check {to} for a direct delivery ({exc})", file=sys.stderr)


def wake_recipient(to: str) -> None:
    """Every message wakes its idle recipient, so delivery never depends on the sender also ringing it: the orchestrator,
    one named agent, or every active agent for `all`. Detached, so the sender never waits on claude."""
    root = os.environ.get("SDLC_FLEET_ROOT")
    if not root:
        return
    me = os.environ.get("SDLC_AGENT_NAME")
    if to == "all":
        targets = ["--all"] if me == ORCHESTRATOR else [ORCHESTRATOR]
    else:
        targets = [] if to == me else [to]
    script = str(Path(__file__).with_name("fleet.py"))
    for target in targets:
        text = "Fleet: new message for you; act on it. Save only if your status changed."
        command = [sys.executable, script, "fanout-wake", "--run"] if target == "--all" else [sys.executable, script, "wake", target, text, "--once", "--run"]
        subprocess.Popen(command, cwd=root, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def usage(cmd: str) -> int:
    print(f"unknown command {cmd!r}; use send <to> <text> | inbox [--all] | peek | log", file=sys.stderr)
    return 2


def sent(root: Path, me: str, argv: list[str], unproven: str = "") -> dict:
    record = send((root, me), argv[1], " ".join(argv[2:]), unproven=unproven)
    return {"sent": record}

if __name__ == "__main__":
    import hooktime

    argv = sys.argv[1:]
    sys.exit(hooktime.timed(argv[0], lambda: main(argv)) if argv in (["nudge"], ["deliver"]) else main(argv))
