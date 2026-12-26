#!/usr/bin/env python3
"""The hooks' timing log, kept for reflect: one row per hook process, one file per month, a finished month compressed. Nothing here
changes a verdict: a row is written without output and every logging error is swallowed. Compressing never deletes a row: the plain
file goes only after its compressed copy was read back whole."""
from __future__ import annotations

import contextlib
import os
import resource
import time

QUIET = 86400  # a file is packed only when nobody wrote it for a day: an older copy of the plugin may still append to the old log
FREE_NEEDED = 1 << 30
OLD_LOG = "hooks.jsonl"
MONTHLY = "hooks-????-??.jsonl"
NO_MONTH = "0000-00"
TRY_AGAIN = 3600  # between two starts of the packer: a large log takes a while, and one that cannot be packed stays due


def cpu_ms() -> float:
    """CPU of this process and of the programs it waited for, interpreter start-up included."""
    used = resource.getrusage(resource.RUSAGE_CHILDREN)  # microseconds, where os.times() counts children in steps of 10 ms
    return (time.process_time() + used.ru_utime + used.ru_stime) * 1000


def timed(name: str, hook) -> int:
    startup = time.process_time()  # CPU spent starting the interpreter and importing, which the human waits for too
    began = time.perf_counter()
    code = hook()
    ms = (startup + time.perf_counter() - began) * 1000
    write_row("", "", None, ms, {name: [round(ms, 1), round(cpu_ms(), 1)]})
    return code


def write_row(event: str, tool: str, sid: object, ms: float, checks: dict) -> None:
    """event is "" for a hook run on its own; checks maps a check's name to [wall ms, CPU ms]."""
    try:
        import record  # imported here so a broken logger cannot stop a gate from loading

        if not record.enabled():
            return
        import json
        from pathlib import Path

        ts = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
        sha = record.commit_of(Path(__file__).resolve().parent.parent)
        line = json.dumps({"ts": ts, **({"sha": sha} if sha else {"v": record.version()}), "kind": "hook", "event": event, "tool": tool, "sid": sid,
                           "ms": round(ms, 1), "cpu": round(cpu_ms(), 1), "checks": checks})
        folder = record.data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / f"hooks-{ts[:7]}.jsonl").open("a") as handle:
            handle.write(line + "\n")
        if event and event != "PreToolUse" and packable(folder):  # a gate's time limit is never spent on housekeeping
            start_packer()
    except Exception:  # telemetry must never turn a gate's answer into a crash
        pass


def plain_files(folder) -> list:
    return sorted(folder.glob(MONTHLY)) + sorted(folder.glob(OLD_LOG))


def month_of_name(path) -> str:
    """The month a monthly file or a compressed copy is named for."""
    return path.name[len("hooks-"):].split(".")[0]


def due(path) -> bool:
    finished = path.name == OLD_LOG or month_of_name(path) < time.strftime("%Y-%m", time.gmtime())
    return finished and time.time() - path.stat().st_mtime > QUIET


def has_room(folder) -> bool:
    import shutil

    return shutil.disk_usage(folder).free >= FREE_NEEDED


def packable(folder) -> bool:
    return any(map(due, plain_files(folder))) and has_room(folder)


def start_packer() -> None:
    import subprocess
    import sys

    import record

    tried = record.data_dir() / "hooks.pack.lock"
    with contextlib.suppress(FileNotFoundError):
        if time.time() - tried.stat().st_mtime < TRY_AGAIN:
            return
    tried.touch()
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "pack"], start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@contextlib.contextmanager
def only_one(folder):
    """Yields whether this process holds the packing lock."""
    import fcntl

    with (folder / "hooks.pack.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def pack(folder) -> None:
    with only_one(folder) as mine:
        if not mine:
            return
        for path in plain_files(folder):
            with contextlib.suppress(Exception):  # the file stays as it is, and the next one still gets its turn
                if due(path) and has_room(folder):
                    pack_one(path)


def stamp(first_line: bytes) -> str | None:
    """Names a plain file's compressed copies. A file only grows, so its first line says which file a copy came from."""
    import hashlib

    return hashlib.sha1(first_line).hexdigest()[:12] if first_line.endswith(b"\n") else None


def read_back(paths: list) -> tuple[int, int]:
    """(bytes, rows) the compressed files hold."""
    import gzip

    size = rows = 0
    for path in paths:
        with gzip.open(path, "rb") as handle:
            for line in handle:
                size, rows = size + len(line), rows + 1
    return size, rows


def write_copies(path, mark: str) -> tuple[list, tuple[int, int]]:
    """One compressed copy per month of the rows in `path`, each swapped in whole: (the copies, the bytes and rows read)."""
    import gzip
    import re

    month_of = re.compile(rb'"ts": ?"(\d{4}-\d{2})')
    writers: dict = {}
    size = rows = 0
    with contextlib.ExitStack() as files, path.open("rb") as source:
        for line in source:
            found = month_of.search(line)
            month = found.group(1).decode() if found else NO_MONTH
            if month not in writers:
                final = path.with_name(f"hooks-{month}.{mark}.jsonl.gz")
                writers[month] = (files.enter_context(gzip.open(f"{final}.tmp", "wb")), final)
            writers[month][0].write(line)
            size, rows = size + len(line), rows + 1
    for _, final in writers.values():
        with open(f"{final}.tmp", "rb") as written:
            os.fsync(written.fileno())
        os.replace(f"{final}.tmp", final)
    return [final for _, final in writers.values()], (size, rows)


def pack_one(path) -> None:
    """Compresses one plain file, then removes it if the copies hold all of it and it is still unchanged."""
    before = path.stat()
    with path.open("rb") as source:
        mark = stamp(source.readline())
    if not mark:
        return
    copies, held = write_copies(path, mark)
    if read_back(copies) != held:
        return
    now = path.stat()
    if (now.st_mtime_ns, now.st_size) == (before.st_mtime_ns, before.st_size) and due(path):
        path.unlink()


def lines(folder, since=None):
    """Every row's text once, one at a time, oldest files first; `since` (an aware datetime) skips the months before it. A compressed
    copy whose plain file is still there is left out."""
    from pathlib import Path

    month = since.strftime("%Y-%m") if since else ""
    with contextlib.ExitStack() as files:
        opened, held = [], set()
        for path in plain_files(Path(folder)):
            with contextlib.suppress(OSError):
                handle = files.enter_context(path.open("rb"))  # opened before the copies are listed: a file packed meanwhile is still read
                opened.append((path, handle))
                held.add(stamp(handle.readline()))
                handle.seek(0)
        for path in sorted(Path(folder).glob("hooks-????-??.*.jsonl.gz")):
            if month_of_name(path) >= month and path.name.split(".")[1] not in held:
                yield from packed_lines(path)
        for path, handle in opened:
            wanted = (month_of_name(path) >= month if path.name != OLD_LOG
                      else not since or os.fstat(handle.fileno()).st_mtime >= since.timestamp())
            if wanted:
                yield from (line.decode(errors="replace") for line in handle)


def packed_lines(path):
    import gzip
    import zlib

    with contextlib.suppress(OSError, EOFError, zlib.error), gzip.open(path, "rb") as handle:
        for line in handle:
            yield line.decode(errors="replace")


SAMPLES = {
    "UserPromptSubmit": {"": {"hook_event_name": "UserPromptSubmit", "prompt": "hello", "session_id": "bench"}},
    "PreToolUse": {"Bash": {"tool_input": {"command": "ls"}}, "Write": {"tool_input": {"file_path": "bench.txt"}}},
    "PostToolUse": {"Bash": {"tool_input": {"command": "ls"}, "tool_response": {"stdout": ""}},
                    "Edit": {"tool_input": {"file_path": "bench.txt"}}, "Skill": {"tool_input": {"skill": "sdlc:check"}}},
}


def p95(values: list) -> float:
    import math
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)], 1)


def time_command(command: str, event: dict, cwd: str, env: dict, runs: int) -> float:
    """p95 wall-clock ms of one hook process, interpreter start included: what the human waits for."""
    import json
    import subprocess
    took = []
    for _ in range(runs):
        began = time.perf_counter()
        subprocess.run(command, shell=True, cwd=cwd, input=json.dumps(event), capture_output=True, text=True, env=env)
        took.append((time.perf_counter() - began) * 1000)
    return p95(took)


def bench(hooks_file: str, runs: int, root: str) -> list:
    """For each event and sample tool, the commands a hooks.json would start: p95 each, and the sum if they ran one after another."""
    import json
    import os
    import re
    import subprocess
    import tempfile
    from pathlib import Path
    hooks = json.loads(Path(hooks_file).read_text())["hooks"]
    cwd = tempfile.mkdtemp()
    subprocess.run(["git", "init", "-q"], cwd=cwd)
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("SDLC_")}, "CLAUDE_PLUGIN_ROOT": root, "SDLC_DATA_DIR": cwd}
    rows = []
    for event, tools in SAMPLES.items():
        for tool, sample in tools.items():
            commands = [h["command"] for entry in hooks.get(event, []) if re.fullmatch(entry.get("matcher") or ".*", tool) for h in entry["hooks"]]
            if not commands:
                continue
            payload = {"cwd": cwd, "tool_name": tool, **sample}
            timed = [{"command": c.replace("${CLAUDE_PLUGIN_ROOT}", root), "p95_ms": time_command(c, payload, cwd, env, runs)} for c in commands]
            rows.append({"event": event, "tool": tool, "processes": len(timed), "commands": timed, "total_p95_ms": round(sum(t["p95_ms"] for t in timed), 1)})
    return rows


if __name__ == "__main__":
    import json
    import sys
    from pathlib import Path
    args = sys.argv[1:]
    if args == ["pack"]:
        import record
        pack(record.data_dir())
        sys.exit(0)
    if len(args) < 2 or args[0] != "bench":
        sys.exit("usage: hooktime.py bench <hooks.json> [--runs N] [--root <plugin dir>]")
    option = lambda flag, default: args[args.index(flag) + 1] if flag in args else default
    print(json.dumps(bench(args[1], int(option("--runs", "20")), option("--root", str(Path(__file__).resolve().parent.parent))), indent=2))
