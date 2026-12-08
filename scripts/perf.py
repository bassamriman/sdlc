#!/usr/bin/env python3
"""The measured side of delivered experience: the stack's perf command and the budgets it is held to."""
from __future__ import annotations

import json
import math
import subprocess

import frontend
import state as st


def is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def metrics(text: str) -> list[dict]:
    """One row per output line holding a JSON object, such as {"route": "/", "lcp_ms": 1800, "cls": 0.02}."""
    rows = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def budget_failures(budgets: object, rows: list[dict]) -> list[str]:
    """Why the budgets are not met. A budget nobody measured is a failure, never a pass."""
    if not isinstance(budgets, dict) or not all(is_number(v) for v in budgets.values()):
        return ["budgets in stack.json must be an object of metric: number"]
    failures = []
    for name, limit in budgets.items():
        reported = [row[name] for row in rows if name in row]
        if not reported:
            failures.append(f"{name} not reported: print it as a JSON line, or remove the budget")
        elif not all(is_number(v) for v in reported):
            failures.append(f"{name} reported as something other than a number")
        elif max(reported) > limit:
            failures.append(f"{name} {max(reported)} over budget {limit}")
    return failures


def gate(stack: dict, root) -> bool:
    """True when perf passes or does not apply. It applies when front-end files differ from the base, or the base is unknown."""
    if frontend.changed(root, st.load(str(root)).get("base_sha")) == []:
        return True
    command = stack.get("commands", {}).get("perf")
    if not command:
        print("SKIP perf: front-end files changed and stack.json has no perf command")
        return True
    out = subprocess.run(command, shell=True, cwd=root, capture_output=True, text=True)
    failures = [f"exit {out.returncode}"] if out.returncode else budget_failures(stack.get("budgets", {}), metrics(out.stdout))
    print(f"{'FAIL' if failures else 'PASS'} perf: {command}")
    if failures:
        print("\n".join((out.stdout + out.stderr).strip().splitlines()[-12:] + failures))
    return not failures
