"""Who is calling, answered from what a command cannot rewrite: the processes above it, and the row `claude agents` gives the
session they belong to. Variables only ever narrow the answer, and no evidence is never the owner. Not a sandbox. Python 3.9+."""
from __future__ import annotations

import contextlib
import json
import os
import pwd
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Generator
from pathlib import Path
from typing import NamedTuple

from fleet_file import AGENT_NAME

CLAUDE = re.compile(r"^(?:\S*/)?claude(?:\s|$)|^\S*/claude/versions/|^\S*/claude\.app/Contents/MacOS/claude(?:\s|$)|^\S*node\S*\s+\S*/claude-code/cli\.js")
MARKERS = ("SDLC_AGENT_NAME", "SDLC_AGENT_WORKSPACE", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID")  # a session hands these down
PS_SECONDS, LIST_SECONDS, RELIST_SECONDS = 10, 20, 2.0
USUAL = (os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".local/bin/claude"), "/opt/homebrew/bin/claude", "/usr/local/bin/claude")
MESSAGE_SECONDS = 5  # a message is not held up as long as a verb
ALWAYS = frozenset({"init", "sync", "resume", "pause"})
WITH_RUN = frozenset({"relaunch", "reset", "rename", "wake", "orchestrate", "up", "prune", "retire", "trust", "launch",
                      "fanout", "cleanup", "deps"})
UNANSWERED = "claude agents could not be asked"
STARTS = ("init", "up")  # what /sdlc:orchestrate needs from a session outside the fleet


class Process(NamedTuple):
    pid: int
    ppid: int
    command: str


class Look(NamedTuple):
    chain: list[Process] | None  # this process first, then each parent; None when the processes cannot be listed
    terminal: bool
    sessions: Callable[[], list | None]  # one `claude agents` answer a call; None when it cannot be had
    carried: tuple[str, ...] = ()  # the session variables this command has


class Caller(NamedTuple):
    kind: str  # owner | orchestrator | agent | standing | outside | foreign | unattended | unknown
    name: str
    evidence: str
    orchestrator_live: bool = False
    contradiction: str = ""
    polls: bool = False  # fleet.json lists a standing agent
    unlisted: bool = False  # the processes or the sessions gave no answer

    def line(self) -> str:
        said = f"{self.kind} {self.name}".strip()
        return f"the caller is {said} ({self.evidence}{self.contradiction})"


def process_table() -> dict[int, Process] | None:
    program = "/bin/ps" if os.path.exists("/bin/ps") else "/usr/bin/ps"  # never the PATH's: a command can rewrite it
    try:
        out = subprocess.run([program, "-A", "-o", "pid=,ppid=,command="], capture_output=True, text=True, errors="replace",
                             timeout=PS_SECONDS, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    found = (line.split(None, 2) for line in out.stdout.splitlines())
    return {int(f[0]): Process(int(f[0]), int(f[1]), f[2]) for f in found if len(f) == 3 and f[0].isdigit() and f[1].isdigit()}


def chain_of(pid: int) -> list[Process] | None:
    table = process_table()
    if table is None:
        return None
    chain: list[Process] = []
    seen: set[int] = set()
    while pid in table and pid > 1 and pid not in seen:
        seen.add(pid)
        chain.append(table[pid])
        pid = table[pid].ppid
    return chain or None


def has_terminal() -> bool:
    try:
        os.close(os.open("/dev/tty", os.O_RDWR))
    except OSError:
        return False
    return True


def claude_program(chain: list[Process]) -> str | None:
    """The outermost claude above that names itself by path, which this command did not choose; else one where it is usually
    installed; the PATH's last."""
    for process in reversed(chain):
        program = process.command.split(None, 1)[0]
        if CLAUDE.search(process.command) and os.path.isabs(program) and os.path.isfile(program) and "node" not in Path(program).name:
            return program
    return next((p for p in USUAL if os.path.isfile(p)), None) or shutil.which("claude")


def list_sessions(program: str | None) -> list | None:
    if not program:
        return None
    try:
        home = pwd.getpwuid(os.getuid()).pw_dir  # the account's own: a command can set HOME
        out = subprocess.run([program, "agents", "--json"], capture_output=True, text=True, timeout=LIST_SECONDS, check=True,
                             env={**os.environ, "HOME": home})
        rows = json.loads(out.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else None


def look_now() -> Look:
    chain = chain_of(os.getpid())
    carried = tuple(name for name in MARKERS if os.environ.get(name))
    return Look(chain, has_terminal(), lambda: list_sessions(claude_program(chain or [])), carried)


look: Callable[[], Look] = look_now  # everything who() reads about processes and sessions; tests replace this


def fleet_of(root: Path | None) -> dict | None:
    """The definition, {} when this root has none yet, None when it cannot be read."""
    if root is None or not (root / ".sdlc" / "fleet.json").exists():
        return {}
    try:
        fleet = json.loads((root / ".sdlc" / "fleet.json").read_text())
    except (OSError, ValueError):
        return None
    return fleet if isinstance(fleet, dict) else None


def names_in(fleet: dict, key: str) -> list[str]:
    entries = fleet.get(key)
    return [str(e.get("name")) for e in entries if isinstance(e, dict) and AGENT_NAME.fullmatch(str(e.get("name")))] if isinstance(entries, list) else []


def slot_of(parts: tuple[str, ...], fleet: dict) -> tuple[str, str, Path] | None:
    """(kind, name, folder below the root) of whoever a session started there is."""
    if parts[:1] == ("orchestrator",):
        return "orchestrator", "orchestrator", Path("orchestrator")
    if parts[:2] == (".sdlc", "standing") and len(parts) > 2 and parts[2] in names_in(fleet, "standing"):
        return "standing", parts[2], Path(*parts[:3])
    if parts and parts[0] in names_in(fleet, "agents"):
        return "agent", parts[0], Path(parts[0])
    return None


def under(folder: Path, root: Path) -> bool:
    return folder == root or root in folder.parents


def folder_of(row: dict) -> Path:
    return Path(os.path.realpath(str(row.get("cwd") or os.sep)))


class Where(NamedTuple):
    """One session against the fleet in hand."""
    row: dict
    rows: list
    root: Path | None
    fleet: dict

    def listed(self) -> str:
        return f"its session is {str(self.row.get('name') or '')!r} in {folder_of(self.row)}"


def apart(at: Where) -> Caller:
    """A session whose folder is not in this fleet's."""
    name = str(at.row.get("name") or "")
    if not name.startswith("sdlc/"):
        return Caller("outside", "", f"{at.listed()}, no part of this fleet")
    if at.fleet.get("name") and name.startswith(f"sdlc/{at.fleet['name']}/"):
        return Caller("unknown", "", f"{at.listed()}, a name of this fleet outside its folder")
    return Caller("foreign", "", f"{at.listed()}, of another fleet")


def twins(at: Where, expected: str, home: Path) -> str:
    """The other live sessions that claim the same place."""
    same = (r for r in at.rows if r.get("pid") not in (None, at.row.get("pid")))
    return ", ".join(repr(str(r.get("name"))) for r in same if r.get("name") == expected or under(folder_of(r), home))


def within(at: Where, root: Path) -> Caller:
    """A session whose folder is in this fleet's: its folder and its name must say the same."""
    if not at.fleet:
        return apart(at)  # no fleet there yet: whoever sits in the folder may start one
    slot = slot_of(folder_of(at.row).relative_to(root).parts, at.fleet)
    if slot is None:
        return Caller("unknown", "", f"{at.listed()}, a folder of the fleet that is nobody's")
    kind, who_is, home = slot
    expected = f"sdlc/{at.fleet.get('name')}/{who_is}"
    if at.row.get("name") != expected:
        return Caller("unknown", "", f"{at.listed()}, but a session in that folder is named {expected!r}")
    if others := twins(at, expected, root / home):
        return Caller("unknown", "", f"{at.listed()}, and {others} is there too: two sessions for one {kind}")
    return Caller(kind, "" if kind == "orchestrator" else who_is, at.listed())


def place(at: Where) -> Caller:
    """What this session is to the fleet at its root."""
    root = at.root.resolve() if at.root else None
    return within(at, root) if root and under(folder_of(at.row), root) else apart(at)


def orchestrator_live(rows: list, root: Path | None, fleet: dict) -> bool:
    if root is None:
        return False
    home = root.resolve() / "orchestrator"
    return any(r.get("pid") and (r.get("name") == f"sdlc/{fleet.get('name')}/orchestrator" or under(folder_of(r), home)) for r in rows)


def left_behind(seen: Look) -> Caller:
    """No claude above: the owner's own terminal, or a process nobody stands behind."""
    if seen.carried:
        return Caller("unknown", "", f"no claude process is above this command, yet it carries {', '.join(seen.carried)}: a process a session left behind")
    if not seen.terminal:
        return Caller("unattended", "", "no claude process is above this command, and it has no terminal")
    return Caller("owner", "", "a terminal with no claude process above it")


def session_above(seen: Look) -> tuple[dict, list] | str:
    """(the row of the outermost listed session above, every row), or why there is none."""
    above = [p.pid for p in reversed(seen.chain or [])]  # outermost first: a session started by a session is still the first one's
    rows = seen.sessions()
    if rows is not None and not any(r.get("pid") in above for r in rows):
        time.sleep(RELIST_SECONDS)  # a session that was just resumed is missing for some seconds
        rows = seen.sessions()
    if rows is None:
        return UNANSWERED
    row = next((r for pid in above for r in rows if r.get("pid") == pid), None)
    return (row, rows) if row else "a claude process is above, and claude agents lists none of them"


def identify(root: Path | None, seen: Look) -> Caller:
    if seen.chain is None:
        return Caller("unknown", "", "the processes could not be listed", unlisted=True)
    if not any(CLAUDE.search(p.command) for p in seen.chain):
        return left_behind(seen)
    found, fleet = session_above(seen), fleet_of(root)
    if isinstance(found, str) or fleet is None:
        return Caller("unknown", "", found if isinstance(found, str) else "fleet.json cannot be read", unlisted=found == UNANSWERED)
    at = Where(found[0], found[1], root, fleet)
    return place(at)._replace(orchestrator_live=orchestrator_live(at.rows, root, fleet))


def who(root: Path | None) -> Caller:
    found = identify(root, look())._replace(polls=bool(names_in(fleet_of(root) or {}, "standing")))
    said = os.environ.get("SDLC_AGENT_NAME")
    mine = "orchestrator" if found.kind == "orchestrator" else found.name
    return found._replace(contradiction=f"; SDLC_AGENT_NAME says {said}, and the evidence wins") if said and said != mine else found


def changes(cmd: str, args: list[str]) -> bool:
    """Whether this call changes something of the fleet. A delivery the plugin sends itself does not count: it carries fixed
    words and only hands over a message already on the bus."""
    if cmd == "wake" and {"--once", "--run"} <= set(args) and "--force-restart" not in args:
        return False
    if cmd == "plugin":
        return {"--update", "--run"} <= set(args)
    if cmd == "standing":
        return args[:1] in (["once"], ["run"])
    return cmd in ALWAYS or (cmd in WITH_RUN and "--run" in args)


def permitted(caller: Caller, cmd: str, args: list[str]) -> bool:
    if caller.kind == "owner":
        return True
    if caller.kind == "orchestrator":
        return cmd != "trust"
    if caller.kind == "agent":
        return cmd == "retire" and sorted(args) == sorted([caller.name, "--run"])
    if caller.kind == "outside":
        return cmd in STARTS and not caller.orchestrator_live
    # the one exception: the launchd job that runs the poller has no other proof, and it polls only the standing agents
    # fleet.json lists, under their own budget and gates. changes() lets through only `once` and `run` as standing changes
    return caller.kind == "unattended" and cmd == "standing" and caller.polls


def way(caller: Caller, cmd: str) -> str:
    if cmd == "trust":
        return "Only the owner trusts folders: run it in your own terminal window."
    if caller.kind == "agent":
        return "An agent may only run `fleet.py retire <its own name> --run`; for anything else, ask the orchestrator on the bus."
    if caller.kind in ("outside", "foreign", "standing"):
        return "Tell the orchestrator, or run it in your own terminal."
    return "If you are the owner, run it in a terminal window (a script or a scheduled job lands here too)."


def refusal(root: Path | None, cmd: str, args: list[str]) -> str | None:
    """Why this caller may not run `fleet.py cmd args` on the fleet at `root`; None when it may. A read asks nobody."""
    if not changes(cmd, args):
        return None
    caller = who(root)
    return None if permitted(caller, cmd, args) else f"sdlc: `fleet.py {cmd}` is refused: {caller.line()}. {way(caller, cmd)}"


@contextlib.contextmanager
def waiting(seconds: int) -> Generator[None, None, None]:
    """The listing is given this long, no more."""
    global LIST_SECONDS  # noqa: PLW0603 - read where the listing is asked
    before, LIST_SECONDS = LIST_SECONDS, seconds
    try:
        yield
    finally:
        LIST_SECONDS = before


class Refused(Exception):
    """Nothing proves whose name this command would speak in."""

    def __init__(self, why: str, unlisted: bool = False) -> None:
        super().__init__(why)
        self.unlisted = unlisted


def agreed(root: Path) -> str:
    """The name the variables, the workspace and the current folder all give; "" when any of them differs or is missing."""
    name, workspace = os.environ.get("SDLC_AGENT_NAME", ""), os.environ.get("SDLC_AGENT_WORKSPACE", "")
    if not name or not workspace or name not in [*names_in(fleet_of(root) or {}, "agents"), "orchestrator"]:
        return ""
    home = root.resolve() / name
    return name if Path(workspace).resolve() == home and under(Path.cwd().resolve(), home) else ""


def name_of(root: Path, claimed: Callable[[], str], outsider: str) -> str:
    """Whose name a command speaks in. The evidence decides; what the command carries is read for the owner's own terminal
    only. A session outside the fleet speaks as `outsider` while the fleet has no live orchestrator."""
    found = who(root)
    if found.kind == "owner":
        return claimed()
    if found.kind in ("agent", "orchestrator"):
        return found.name or found.kind
    if found.kind == "outside" and not found.orchestrator_live:
        return outsider
    raise Refused(f"{found.line()}. {way(found, '')}", found.unlisted)
