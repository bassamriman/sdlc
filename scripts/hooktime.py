#!/usr/bin/env python3
"""Time a hook for reflect without touching its verdict: same return value, no output, every logging error swallowed."""
from __future__ import annotations

import time
from typing import Callable


def timed(name: str, hook: Callable[[], int]) -> int:
    startup = time.process_time()  # CPU spent starting the interpreter and importing, which the human waits for too
    began = time.perf_counter()
    code = hook()
    try:
        log(name, (startup + time.perf_counter() - began) * 1000, how="process")
    except Exception:  # telemetry must never turn a gate's answer into a crash
        pass
    return code


def log(name: str, ms: float, *, how: str = "dispatch") -> None:
    """how: "process" includes interpreter start-up, "dispatch" is one check inside the shared process; reflect never compares the two."""
    import record  # imported here so a broken logger cannot stop a gate from loading

    if record.enabled():
        record.append({"kind": "hook", "hook": name, "how": how, "ms": round(ms, 1)}, log="hooks")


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
    if len(args) < 2 or args[0] != "bench":
        sys.exit("usage: hooktime.py bench <hooks.json> [--runs N] [--root <plugin dir>]")
    option = lambda flag, default: args[args.index(flag) + 1] if flag in args else default
    print(json.dumps(bench(args[1], int(option("--runs", "20")), option("--root", str(Path(__file__).resolve().parent.parent))), indent=2))
