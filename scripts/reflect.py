#!/usr/bin/env python3
"""Aggregate the usage and feedback logs into the facts /sdlc:reflect reasons from. Prints JSON, never edits anything."""
from __future__ import annotations

import datetime as dt
import json
import math
import sys
from collections import Counter
from pathlib import Path
from statistics import median
from typing import NamedTuple

import events
import hooktime
import record
from mission import mission, who_of

DAYS, TOP, REPEAT_SECONDS = 7, 15, 120  # the window is time, not records: 5,000 rows were two days of fleet traffic
HOOK_BUDGET_MS, REGRESSION = 50, 1.2  # wall p95 per hook; a commit 20% above the one before in median CPU time is a regression
REGRESSION_MS, MIN_CALLS = 5, 5  # a smaller rise, or fewer timed calls on either side, is noise and not the code


def read(log: str, days: float | None = None) -> list[dict]:
    """Rows of one log from the last `days` days (all of them when None, which is how feedback is read, an old open entry still counts)."""
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)) if days is not None else None
    rows = []
    for line in lines_of(log, since):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if well_formed(row) and (since is None or dt.datetime.fromisoformat(row["ts"]) >= since):
            rows.append(row)
    return rows


def lines_of(log: str, since: dt.datetime | None):
    """One line at a time; the hooks log is in monthly files, and only the months since `since` are opened."""
    if log == "hooks":
        yield from hooktime.lines(record.data_dir(), since)
        return
    try:
        with (record.data_dir() / f"{log}.jsonl").open(errors="replace") as handle:
            yield from handle
    except OSError:
        return


def only_fleet(rows: list[dict], fleet: str | None) -> list[dict]:
    return rows if fleet is None else [r for r in rows if fleet in (r.get("epic"), r.get("cwd"))]


def by_fleet(rows: list[dict]) -> dict:
    """One block per epic and agent (or folder outside a fleet), so a busy fleet cannot drown the others."""
    out: dict = {}
    for name in sorted({n for r in rows if (n := who_of(r))}):
        mine = [r for r in rows if who_of(r) == name]
        who = Counter(r.get("by") for r in mine)
        out[name] = {"records": len(mine), "human": who["human"], "fleet": who["fleet"], "model": who["model"],
                    "failures": sum(1 for r in mine if r.get("ok") is False), "skills": [list(x) for x in Counter(skill_names(mine)).most_common(5)]}
    return out


def well_formed(row: object) -> bool:
    """Parse at the boundary: later code indexes kind, ts and (for skill rows) skill without checks."""
    if not isinstance(row, dict) or not isinstance(row.get("kind"), str) or not isinstance(row.get("ts"), str):
        return False
    try:
        if dt.datetime.fromisoformat(row["ts"]).tzinfo is None:  # windows compare against an aware time
            return False
    except ValueError:
        return False
    return row["kind"] != "skill" or isinstance(row.get("skill"), str)


def skill_dirs() -> list[str]:
    root = Path(__file__).resolve().parent.parent / "skills"
    return sorted(p.name for p in root.iterdir() if (p / "SKILL.md").exists()) if root.is_dir() else []


def own_skill(name: object) -> str | None:
    """The directory name for a skill of this plugin (`sdlc:plan` or bare `plan`); None for other plugins' skills or junk."""
    if not isinstance(name, str):
        return None
    prefix, _, rest = name.rpartition(":")
    return rest if prefix in ("", "sdlc") and rest else None


def skill_names(rows: list[dict]) -> list[str]:
    return [r["skill"] for r in rows if r["kind"] == "skill" and isinstance(r.get("skill"), str)]


def seconds_between(a: dict, b: dict) -> float:
    return (dt.datetime.fromisoformat(b["ts"]) - dt.datetime.fromisoformat(a["ts"])).total_seconds()


def unresolved_intents(rows: list[dict]) -> list[str]:
    found = []
    for i, row in enumerate(rows):
        following = [r["kind"] for r in rows[i + 1:i + 4]]
        if row["kind"] == "intent" and "skill" not in following:
            found.append(row["text"][:120])
    return found[-TOP:]


def sequences(rows: list[dict]) -> Counter:
    skills = skill_names(rows)
    return Counter(f"{a} > {b}" for a, b in zip(skills, skills[1:]) if a != b)


def repeats(rows: list[dict]) -> Counter:
    skills = [r for r in rows if r["kind"] == "skill"]
    return Counter(b["skill"] for a, b in zip(skills, skills[1:]) if a["skill"] == b["skill"] and seconds_between(a, b) < REPEAT_SECONDS)


def p95(values: list[float]) -> float:
    return sorted(values)[math.ceil(0.95 * len(values)) - 1]


class Sample(NamedTuple):
    name: str  # a check, or "<event> <tool>" for a whole hook process
    how: object  # the way it was timed: wall times measured differently are not compared
    version: str  # the plugin's commit, or its version in a copy without one
    ms: float
    cpu: float | None


def is_number(value: object) -> bool:
    return isinstance(value, (int, float))


def samples(row: dict) -> list[Sample]:
    checks = row.get("checks")
    if not isinstance(checks, dict):  # one row per check, written by earlier copies of the plugin
        name, ms = row.get("hook"), row.get("ms")
        version = str(row.get("sha") or row.get("v"))
        return [Sample(name, row.get("how"), version, ms, None)] if isinstance(name, str) and is_number(ms) else []
    event, version = row.get("event"), str(row.get("sha") or row.get("v"))
    how = "dispatch" if event else "process"
    found = [Sample(name, how, version, *times) for name, times in checks.items()
             if isinstance(times, list) and len(times) == 2 and all(map(is_number, times))]
    if event and is_number(row.get("ms")) and is_number(row.get("cpu")):
        found.append(Sample(f"{event} {row.get('tool') or ''}".strip(), "event", version, row["ms"], row["cpu"]))
    return found


def timing(found: list[Sample]) -> dict:
    """One hook at its latest commit: wall time against the budget, and median CPU against the commit before that has it."""
    found = [s for s in found if s.how == found[-1].how]  # a whole process and one check inside it cost differently
    versions = list(dict.fromkeys(s.version for s in found))
    current = [s for s in found if s.version == versions[-1]]
    cpu_at = lambda version: [s.cpu for s in found if s.version == version and s.cpu is not None]
    earlier = [version for version in reversed(versions[:-1]) if cpu_at(version)]
    previous = next((v for v in earlier if len(cpu_at(v)) >= MIN_CALLS), earlier[0] if earlier else None)  # a commit hardly run is no baseline
    cpu, before = cpu_at(versions[-1]), cpu_at(previous)
    now, then = median(cpu) if cpu else None, median(before) if before else None
    enough = min(len(cpu), len(before)) >= MIN_CALLS
    wall = p95([s.ms for s in current])
    return {"count": len(current), "p95_ms": wall, "max_ms": max(s.ms for s in current), "over_budget": wall > HOOK_BUDGET_MS,
            "cpu_ms": now, "previous_cpu_ms": then, "regressed": enough and now is not None and then is not None and now > then * REGRESSION and now - then >= REGRESSION_MS,
            "commit": versions[-1], "previous_commit": previous}


def hook_latency(rows: tuple | list) -> dict:
    by_name: dict = {}
    for row in sorted((r for r in rows if r["kind"] == "hook"), key=lambda r: r.get("ts", "")):
        for sample in samples(row):
            by_name.setdefault(sample.name, []).append(sample)
    return {"budget_ms": HOOK_BUDGET_MS, "hooks": {name: timing(by_name[name]) for name in sorted(by_name)}}


def feedback_view(feedback: list[dict], show_all: bool) -> list[dict]:
    """Entries with their id and resolved_by; only the open ones unless asked for all."""
    closed = {r["of"]: r.get("resolved_by") for r in feedback if r["kind"] == "resolution" and isinstance(r.get("of"), str)}
    entries = [{"id": record.feedback_id(f), "ts": f["ts"], "about": f.get("about"), "text": f["text"], "resolved_by": closed.get(record.feedback_id(f))}
               for f in feedback if f["kind"] == "feedback" and isinstance(f.get("text"), str)]
    return [e for e in entries if show_all or e["resolved_by"] is None][-TOP:]


def summary(rows: list[dict], feedback: list[dict], hooks: tuple | list = (), *, show_all: bool = False,
            since: dt.datetime | None = None, merge_rows: list[dict] | None = None) -> dict:
    return {
        "window": {"records": len(rows), "from": rows[0]["ts"] if rows else None, "to": rows[-1]["ts"] if rows else None},
        "skills": Counter(skill_names(rows)).most_common(),
        "unused": sorted(set(skill_dirs()) - {own_skill(n) for n in skill_names(rows)}),
        "skill_failures": Counter(r["skill"] for r in rows if r["kind"] == "skill" and r.get("ok") is False and isinstance(r.get("skill"), str)).most_common(TOP),
        "sequences": sequences(rows).most_common(TOP),
        "repeats_within_2min": repeats(rows).most_common(TOP),
        "commands": Counter(r["sig"] for r in rows if r["kind"] == "cmd").most_common(TOP),
        "intents_without_skill": unresolved_intents(rows),
        "scan_rules": Counter(rule for r in rows if r["kind"] == "scan" for rule in r.get("rules", [])).most_common(TOP),
        "hook_latency": hook_latency(hooks),
        "fleets": by_fleet(rows),
        "mission": mission(rows, since, merge_rows),
        "loop": events.summarise(rows),
        "feedback": feedback_view(feedback, show_all),
    }


def option(name: str, default: str | None) -> str | None:
    args = sys.argv[1:]
    return args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else default


def window_days() -> float:
    try:
        return float(option("--days", str(DAYS)))
    except ValueError:
        return float(DAYS)


def main() -> int:
    days, fleet = window_days(), option("--fleet", None)
    rows, feedback, hooks = only_fleet(read("usage", days), fleet), read("feedback", None), read("hooks", days)
    if not rows and not feedback and not hooks:
        print(json.dumps({"insufficient_data": True, "hint": "python3 record.py on, then use the plugin for a while; or widen --days"}))
        return 0
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)  # a merge is dated by merged_at, not by when its row was written
    before = only_fleet(read("usage", 2 * days + 14), fleet)  # followed_by_a_fix judges two periods that ended 14 days ago
    print(json.dumps({"days": days, **summary(rows, feedback, hooks, show_all="--all" in sys.argv[1:], since=since, merge_rows=before)}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
