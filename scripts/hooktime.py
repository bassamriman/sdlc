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
        log(name, (startup + time.perf_counter() - began) * 1000)
    except Exception:  # telemetry must never turn a gate's answer into a crash
        pass
    return code


def log(name: str, ms: float) -> None:
    import record  # imported here so a broken logger cannot stop a gate from loading

    if record.enabled():
        record.append({"kind": "hook", "hook": name, "ms": round(ms, 1)}, log="hooks")
