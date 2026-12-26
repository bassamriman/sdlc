#!/usr/bin/env python3
"""Run the stack's check sequence in order, stop at the first failure, record a green tree."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import events
import gates
import guard
import perf
import state as st
from check_queue import POLL_S, WAIT_REPEAT_S, Turn, acquire_slot, read_holder, slot_limit


MISSING_TOOL = re.compile(r"command not found|Failed to spawn|No such file or directory: '[^']+'|not found in PATH|is not recognized", re.I)
TIMEOUT_S = 1800  # a step's limit when the definition has no timeout_s
LIGHT = ("lint", "format")  # steps quick enough to run beside another check
# tests that never loaded did not run, so their count says nothing about the ratchet
NOT_RUN = re.compile(r"^(?:!+ Interrupted:|ImportError: Failed to import test module|ImportError while importing test module)", re.MULTILINE)  # the runner's own lines, not quoted source
# how the summary line of ruff, ty, mypy, tsc, eslint, unittest and pytest gives its findings: (the line, the numbers on it)
SUMMARIES = (
    (r"^Found \d+ (?:errors?|diagnostics?)\b.*", r"Found (\d+)"),
    (r"^✖ \d+ problems?\b.*", r"✖ (\d+)"),
    (r"^FAILED \(.*\)", r"(?:failures|errors)=(\d+)"),
    (r"^.*\b(?:failed|errors?)\b.* in [\d.]+s\b.*", r"(\d+) (?:failed|errors?)\b"),
)


def findings(text: str, pattern: str | None) -> int | None:
    """The findings the last summary line reports, or None when the output has no count to hold against a ratchet."""
    if pattern:
        found = re.findall(pattern, text, re.MULTILINE)
        return int(found[-1]) if found else None
    matches = [(m.start(), m.group(0), number) for line, number in SUMMARIES for m in re.finditer(line, text, re.MULTILINE)]
    if not matches:
        return None
    _, line, number = max(matches)  # the latest summary in the output is the tool's own; earlier ones may be printed by the code under test
    return sum(map(int, re.findall(number, line)))


def time_limit(stack: dict, name: str) -> float:
    value = stack.get("timeout_s", TIMEOUT_S)
    return value.get(name, TIMEOUT_S) if isinstance(value, dict) else value


def measure(command: str, cwd, pattern: str | None = None, timeout: float = TIMEOUT_S, full: list | None = None) -> tuple[str, str, int | None]:
    """pass, fail or missing (the tool could not be started), the output tail, and a red run's findings count when it has one."""
    partial: list = []
    keep = [NOT_RUN, *(re.compile(line) for line, _ in SUMMARIES), *([re.compile(pattern)] if pattern else [])]
    out, why = perf.bounded(command, cwd, timeout, partial, "timeout_s", note_step, keep)
    text = ("".join(partial) if out is None else out.stdout + out.stderr).strip()
    tail = "\n".join(text.splitlines()[-12:])
    if full is not None:
        full.append(text)
    if out is None:  # no result is never missing and never ratcheted
        return "fail", f"{tail}\n{why}".lstrip(), None
    if out.returncode == 0:
        return "pass", tail, None
    if out.returncode in perf.NOT_STARTED:
        return "missing", tail, None
    count = None if NOT_RUN.search(text) else findings(text, pattern)  # findings quote source, so with a count the text does not say what started
    return ("missing" if count is None and MISSING_TOOL.search(text[-600:]) else "fail"), tail, count


def run(command: str, cwd, ratchet: int | None = None, pattern: str | None = None, timeout: float = TIMEOUT_S, full: list | None = None) -> tuple[str, str]:
    """measure, held to the ratchet: ratchet means red with no more findings than recorded."""
    verdict, tail, count = measure(command, cwd, pattern, timeout, full)
    if verdict == "fail" and ratchet is not None and count is not None:
        if count <= ratchet:
            return "ratchet", f"{count} of at most {ratchet}"
        return "fail", f"{tail}\n{count} findings, the ratchet allows {ratchet}"
    return verdict, tail


def definition_hash(stack: dict) -> str:
    """Names what "green" ran: the commands and their order, as loaded."""
    return st.fingerprint(stack)[:12]


def run_one(name: str, stack: dict, root) -> str:
    command = stack["commands"][name]
    full: list = []
    verdict, shown = run(command, root, stack.get("ratchet", {}).get(name), stack.get("count", {}).get(name), time_limit(stack, name), full)
    if verdict == "ratchet":
        print(f"RATCHET {name}: {shown}: {command}")
        perf.keep_output(root, name, "".join(full))
        return verdict
    print(f"{verdict.upper()} {name}: {command}")
    if verdict != "pass":
        print(shown)
        perf.keep_output(root, name, "".join(full))
    return verdict


def tested(verdicts: dict) -> bool:
    return any(name.startswith("test") and verdict in ("pass", "ratchet") for name, verdict in verdicts.items())


NAMED = 10  # paths said when the tree changed under a run


def what_ran_on(stack: dict, root) -> tuple[tuple, str, str | None]:
    """(tree, definition, base tip): what a green record speaks for."""
    return st.snapshot(str(root)), st.fingerprint(stack), st.base_tip(st.load(str(root)), str(root))


def moved(before: tuple, root) -> list[str]:
    """Why the run does not speak for what is there now; empty when nothing changed under it."""
    tree, definition, base = before
    current = st.definition(root)
    after = st.snapshot(str(root))
    why = []
    if isinstance(current, str) or st.fingerprint(current) != definition:
        why.append(f"the check definition changed ({st.definition_file(root).name})")
    if st.base_tip(st.load(str(root)), str(root)) != base:  # another worktree's merge or fetch moves it: the merge gate asks
        print("note: the base moved while the check ran; the record names the base it started with")
    if after != tree:
        names = st.differing(str(root), tree, after)
        shown = names[:NAMED]
        tracked = set(st.git(root, "--literal-pathspecs", "ls-files", "-z", "--", *shown).split("\0")) if shown else set()
        said = ", ".join(f"tracked: {n}" if n in tracked else n for n in shown) or "HEAD"
        more = f" and {len(names) - NAMED} more" if len(names) > NAMED else ""
        why.append(f"the tree changed while the check ran: {said}{more}")
        if tracked - {""}:
            why.append("A step that writes a tracked file (a snapshot, a formatter): keep what it wrote, run the check again, commit it with your change.")
        if any(name not in tracked and after[1].get(name, "gone") != "gone" for name in shown):
            why.append("A new file that git neither tracks nor ignores: add it to .gitignore, or commit it when it belongs to the project.")
        why.append("It may also have been an edit from outside the check: then run the check again.")
    return why


def run_checks(stack: dict, root, perf_ran: dict | None = None, waited: float = 0.0, unmoved: Callable[[], list[str]] | None = None,
               failed: Callable[[], None] | None = None) -> dict | None:
    """Each step's verdict, or None when the tree is not green: a step failed (the run stops there) or nothing ran. Given
    `perf_ran`, the perf gate follows a green sequence and its verdict goes there. The run leaves one row, red or not."""
    verdicts: dict = {}
    seconds: dict = {}
    green = False
    try:
        passed = run_sequence(stack, root, verdicts, seconds)
        if passed and perf_ran is not None:
            began = time.monotonic()
            passed = perf.gate(stack, root, note_step, perf_ran)
            if perf_ran:
                seconds["perf"] = round(time.monotonic() - began, 2)
        changed = unmoved() if passed and unmoved else []
        if changed:
            print("NOT GREEN, nothing was recorded: " + "\n".join(changed))
            passed = False
        green = passed  # only now: an interrupted gate leaves a red row
        if failed and "fail" in (*verdicts.values(), *(perf_ran or {}).values()):  # a step ran and said no; MISSING says nothing
            failed()
    finally:
        events.check(str(root), {"definition": definition_hash(stack), "steps": {**verdicts, **(perf_ran or {})}, "green": green,
                                 "tested": tested(verdicts), "seconds": seconds, "waited": round(waited, 2),
                                 "mode": stack.get("mode"), "head": st.head_sha(str(root))})
    return verdicts if green else None


def green_line(verdicts: dict, perf_ran: dict) -> str:
    ran = ", ".join(f"{name} {verdict}" for name, verdict in {**verdicts, **perf_ran}.items() if verdict != "skip") or "no step"
    if tested(verdicts):
        return f"GREEN ({ran}): tree recorded, commit is unblocked"
    return f"GREEN, NO TEST RAN ({ran}): tree recorded, commit is unblocked. Do not report this as tested."


def run_sequence(stack: dict, root, verdicts: dict, seconds: dict) -> bool:
    commands = stack.get("commands", {})
    for name in stack.get("check", []):
        if name in stack.get("unavailable", {}):
            print(f"MISSING {name}: {stack['unavailable'][name]} could not start at init. Install the tool, then /sdlc:init")
            verdicts[name] = "missing"
            return False
        if not commands.get(name) and (root / st.DEFINITION).exists():
            print(f"MISSING {name}: {st.DEFINITION} declares the step and no command")
            verdicts[name] = "missing"
            return False
        if not commands.get(name):
            print(f"SKIP {name}: no command in stack.json")
            verdicts[name] = "skip"
            continue
        began = time.monotonic()
        verdicts[name] = run_one(name, stack, root)
        seconds[name] = round(time.monotonic() - began, 2)
        if verdicts[name] not in ("pass", "ratchet"):
            return False
    if stack.get("mode") == "docs-only":
        print("DOCS-ONLY: this repo has no runnable test command (init recorded mode docs-only); only the checks above ran. Add a command to .sdlc/stack.json and drop mode once code lands")
        return True
    if any(verdict != "skip" for verdict in verdicts.values()):
        return True
    print("RED: nothing ran; fill commands in .sdlc/stack.json")
    return False


HELD = "SDLC_CHECK_SLOT_HELD"  # inherited by the gate's commands, so a check they run does not wait on its parent's slot


SLOT: dict = {}  # the held slot's file and holder, so each step can record its process group


def started_at(pid: int) -> str:
    """When the process started, as ps says it: what tells a process from a later one with the same pid."""
    env = {**os.environ, "LC_ALL": "C", "TZ": "UTC"}
    try:
        return subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, env=env, check=False, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""  # unknown: nothing is ended on the strength of it


def write_holder(handle, holder: dict) -> None:
    handle.truncate(0)
    handle.write(json.dumps(holder))
    handle.flush()


def note_step(pgid: int) -> None:
    if SLOT:
        write_holder(SLOT["file"], {**SLOT["holder"], "pgid": pgid, "pgid_started": started_at(pgid)})


def alive(send, target: int) -> bool:
    """os.kill or os.killpg with signal 0: whether anything is there."""
    try:
        send(target, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def end_orphan(holder: dict) -> None:
    """A check killed from outside leaves its step running. End that group only when its leader is provably the one recorded."""
    pid, pgid = holder.get("pid"), holder.get("pgid")
    if type(pid) is not int or type(pgid) is not int or min(pid, pgid) <= 1 or pgid == os.getpgrp():
        return
    if alive(os.kill, pid) or not alive(os.killpg, pgid):
        return
    if not holder.get("pgid_started") or started_at(pgid) != holder["pgid_started"]:
        print(f"check slot: process group {pgid} may be left over from a dead check; that cannot be confirmed, so nothing was ended")
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGKILL)
    print(f"check slot: ended process group {pgid}, left running by a check that died")


def queues(stack: dict) -> bool:
    """Whether the check is heavy enough to take a slot: anything but lint and format steps, or a perf command."""
    commands = stack.get("commands", {})
    return bool(commands.get("perf")) or any(commands.get(n) and n not in LIGHT for n in stack.get("check", []))


@contextlib.contextmanager
def check_slot(stack: dict | None = None, turn: Turn | None = None):
    """Hold one of the fleet's check slots while the gate runs, so many agents do not run heavy tests at once; given a
    definition that only lints, take none. `turn` says what waits and since when. The lock goes with the process, so a
    killed check frees its slot."""
    root = os.environ.get("SDLC_FLEET_ROOT")
    limit = slot_limit(Path(root)) if root and not os.environ.get(HELD) and (stack is None or queues(stack)) else None
    if limit is None:
        yield
        return
    folder = Path(root) / ".sdlc" / "slots"
    folder.mkdir(parents=True, exist_ok=True)
    with acquire_slot(folder, limit, turn) as handle:
        os.environ[HELD] = "1"
        end_orphan(read_holder(Path(handle.name)))
        holder = {"agent": os.environ.get("SDLC_AGENT_NAME") or "unknown", "pid": os.getpid(), "since": time.time()}
        write_holder(handle, holder)
        SLOT.update(file=handle, holder=holder)
        try:
            yield
        finally:
            SLOT.clear()


RECORD = Path(__file__).resolve().parent.parent / "skills" / "check" / "references" / "record.md"  # the commit gate refuses a message without it


UNDESIGNED = "WARNING: source changed and nothing under docs/design/ did: the commit will be refused until a docs/design/ file is updated"


def undesigned(root) -> bool:
    """The commit gate's record rule, asked before the time is spent: it warns and changes no verdict."""
    current = gates.current()
    if "off" in (current.get("record"), current.get("commit")):
        return False
    changed = st.changed_paths(root)
    source = any(path.rsplit(".", 1)[-1] in guard.SOURCE_EXT for path in changed)
    return source and not any(path.startswith("docs/design/") for path in changed)


def never_tests(stack: dict, root) -> bool:
    """A tracked definition under which no test runs, at a commit or before a merge."""
    commands = stack.get("commands", {})
    steps = [*stack.get("check", []), *stack.get("land", [])]
    return st.definition_file(root).name == st.DEFINITION and not any(s.startswith("test") and commands.get(s) for s in steps)


RESULT, RUNNING = "result.json", "running.lock"  # in .sdlc/check/: the last run's lines and verdict; held while one runs


class Tee:
    """What the check prints, also kept, so --wait can print it again."""

    def __init__(self, out) -> None:
        self.out, self.said = out, []

    def write(self, text: str) -> int:
        self.said.append(text)
        return self.out.write(text)

    def flush(self) -> None:
        self.out.flush()


def check_folder(root) -> Path:
    folder = Path(root) / ".sdlc" / "check"
    folder.mkdir(parents=True, exist_ok=True)
    st.exclude_from_git(Path(root))
    return folder


NESTED = "SDLC_CHECK_NESTED"  # inherited by the steps: a check they run waits for no clone, or two could wait for each other


def clock(since) -> str:
    return time.strftime("%H:%M", time.localtime(since))


@contextlib.contextmanager
def one_in_clone(root):
    """One check per clone: a second one waits here and takes no place for a slot. Yields whether it waited."""
    if os.environ.get(NESTED) or os.environ.get(HELD):
        yield False
        return
    lock = check_folder(root) / RUNNING
    with lock.open("a") as handle:
        said = None
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if said is None or time.monotonic() - said >= WAIT_REPEAT_S:
                    first = read_holder(lock)
                    known = type(first.get("pid")) is int and type(first.get("since")) is float
                    named = f" since {clock(first['since'])} (pid {first['pid']})" if known else ""
                    print(f"WAIT: a check is running in this clone{named}", flush=True)
                    said = time.monotonic()
                time.sleep(POLL_S)
        write_holder(handle, {"pid": os.getpid(), "since": time.time()})
        os.environ[NESTED] = "1"
        try:
            yield said is not None
        finally:
            os.environ.pop(NESTED, None)


def speaks_for(root, result: dict, arrived: int) -> bool:
    """Whether the answer of a run that ended since `arrived` holds now: the same definition and base, and for a green one the
    record of this tree, for a red one a step that failed on the very tree."""
    code, finished, current = result.get("code"), result.get("finished"), st.definition(root)
    if isinstance(current, str) or type(code) is not int or code not in (0, 1) or type(finished) is not int or finished <= arrived:
        return False
    if result.get("definition") != st.fingerprint(current) or result.get("base") != st.base_tip(st.load(str(root)), str(root)):
        return False
    return recorded_green(root) if code == 0 else bool(result.get("failed")) and result.get("tree") == st.tree_hash(str(root))


def passed_on(root, arrived: int) -> int | None:
    """Print the answer of the check this one waited for and return its exit code; None when this one has to run."""
    result = read_holder(check_folder(root) / RESULT)  # a run that died left none
    try:
        if not speaks_for(root, result, arrived):
            return None
    except st.GitError:
        return None  # its own run says what git said
    print(f"result of the check that ran here since {clock(result.get('since'))}")
    print(result.get("lines", ""), end="")
    return int(result["code"])


@contextlib.contextmanager
def announced(root):
    """Leave the run's lines and verdict behind; a run that dies leaves none."""
    folder = check_folder(root)
    (folder / RESULT).unlink(missing_ok=True)
    ran: dict = {}
    said = Tee(sys.stdout)
    with contextlib.redirect_stdout(said):
        yield ran
    st.replace(folder / RESULT, json.dumps({**ran, "finished": time.time_ns(), "lines": "".join(said.said)}))


def wait_for_running(root) -> tuple[bool, dict]:
    """Block while a check runs in this clone; whether one did, and the last result, read before another can start."""
    folder = check_folder(root)
    with (folder / RUNNING).open("a") as handle:
        waited = False
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("WAIT: a check is running in this clone", flush=True)
            fcntl.flock(handle, fcntl.LOCK_EX)
            waited = True
        return waited, read_holder(folder / RESULT)


def recorded_green(root) -> bool:
    """The record speaks for this tree: as checked, or committed whole since."""
    definition, state = st.definition(root), st.load(str(root))
    if isinstance(definition, str) or state.get("checked_definition") != st.fingerprint(definition):
        return False
    if state.get("checked_hash") == st.tree_hash(str(root)):
        return True
    committed = state.get("checked_commit_tree")
    return bool(committed) and not st.status_entries(Path(root))[1] and st.git(root, "rev-parse", "--verify", "-q", "HEAD^{tree}").strip() == committed


def wait(root) -> int:
    waited, result = wait_for_running(root)
    code, lines = result.get("code"), result.get("lines", "")
    if waited and code is None:
        print("the check ended without a result: run it again")
        return 2
    if code not in (0, None) and (waited or result.get("tree") == st.tree_hash(str(root))):
        print(lines, end="")
        return int(code)
    if recorded_green(root):
        print(lines if code == 0 and lines else "GREEN: recorded for this tree\n", end="")
        return 0
    if waited:
        print(lines, end="")
        print("that check does not speak for the tree as it is now: run it again")
    else:
        print("no check is running and none is recorded for this tree")
    return 2


def main(argv: list[str] | None = None) -> int:
    root = st.root()
    if "--wait" in (argv or []):
        try:
            return wait(root)
        except st.GitError as exc:
            print(f"git could not read the tree: {exc}")
            return 2
    stack = st.definition(root)
    if isinstance(stack, str):
        print(stack)
        return 2
    arrived = time.time_ns()  # kept through a wait for this clone, so being polite sends nobody to the end of the queue
    with one_in_clone(root) as waited:
        if waited and (code := passed_on(root, arrived)) is not None:
            return code
        with announced(root) as ran:
            ran.update(arrived=arrived, since=time.time())
            try:
                ran["code"] = gate(root, stack, ran)
            except st.GitError as exc:
                print(f"NOT GREEN, nothing was recorded: git could not read the tree: {exc}")
                ran["code"] = 1
        return ran["code"]


def gate(root, stack: dict, ran: dict) -> int:
    """Run the definition and record a green tree; `ran` gets the tree it ran on."""
    warnings = [UNDESIGNED] if undesigned(root) else []
    if never_tests(stack, root):
        print(f"WARNING: {st.DEFINITION}: no test step in check or land, so no test ever runs for this repository", flush=True)
    perf_ran: dict = {}
    began = time.monotonic()
    with check_slot(stack, Turn("check", ran.get("arrived"))):
        waited = time.monotonic() - began
        for line in warnings:
            print(line, flush=True)
        current = st.definition(root)  # it may have changed while the slot was busy
        if isinstance(current, str):
            print(current)
            return 2
        stack = current
        before = what_ran_on(stack, root)
        ran.update(tree=st.hash_of(before[0]), definition=before[1], base=before[2])
        committed: list = []

        def unmoved() -> list[str]:
            committed.append(st.commit_tree(str(root)))  # only a passing run pays for it, and the compare covers it
            return moved(before, root)

        def failed() -> None:
            ran["failed"] = True  # a step said no: the one red another check may take
            try:
                st.forget_green(before[0], str(root))
            except st.RecordError as exc:
                print(f"the earlier green record of this tree was not removed, run the check again: {exc}")

        verdicts = run_checks(stack, root, perf_ran, waited, unmoved, failed)
    if verdicts is not None:
        try:
            st.mark_checked(definition=before[1], steps=verdicts, seen=(st.hash_of(before[0]), before[2], committed[-1]))
        except st.RecordError as exc:
            print(f"NOT GREEN, nothing was recorded: {exc}")
            return 1
        print(green_line(verdicts, perf_ran))
        print(f"commit record template: {RECORD}")
    for line in warnings:
        print(line)
    return 1 if verdicts is None else 0


if __name__ == "__main__":
    for number in (signal.SIGTERM, signal.SIGHUP):  # so what is open is closed and removed on the way out
        if signal.getsignal(number) != signal.SIG_IGN:
            signal.signal(number, perf.terminated)
    sys.exit(main(sys.argv[1:]))
