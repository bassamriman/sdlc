#!/usr/bin/env python3
"""Aggregate the usage and feedback logs into the facts /sdlc:reflect reasons from. Prints JSON, never edits anything."""
from __future__ import annotations

import datetime as dt
import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path

import events
import record

DAYS, TOP, REPEAT_SECONDS = 7, 15, 120  # the window is time, not records: 5,000 rows were two days of fleet traffic
HOOK_BUDGET_MS, REGRESSION = 50, 1.2  # p95 per hook; a version 20% slower than the one before is a regression


def read(log: str, days: float | None = None) -> list[dict]:
    """Rows of one log from the last `days` days (all of them when None, which is how feedback is read, an old open entry still counts)."""
    try:
        lines = (record.data_dir() / f"{log}.jsonl").read_text().splitlines()
    except OSError:
        return []
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)) if days is not None else None
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if well_formed(row) and (since is None or dt.datetime.fromisoformat(row["ts"]) >= since):
            rows.append(row)
    return rows


def only_fleet(rows: list[dict], fleet: str | None) -> list[dict]:
    return rows if fleet is None else [r for r in rows if fleet in (r.get("epic"), r.get("cwd"))]


def who_of(row: dict) -> str | None:
    """epic/agent for a fleet row, so two epics' agents of one name stay apart; the folder for any other session."""
    agent, epic = row.get("agent"), row.get("epic")
    if isinstance(agent, str):
        return f"{epic}/{agent}" if isinstance(epic, str) else agent
    return epic if isinstance(epic, str) else row.get("cwd") if isinstance(row.get("cwd"), str) else None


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


def timing(rows: list[dict]) -> dict:
    """One hook's latest plugin version against its budget and against the version before it, both timed the way the newest row was."""
    rows = [r for r in rows if r.get("how") == rows[-1].get("how")]
    versions = list(dict.fromkeys(str(r.get("v")) for r in rows))
    current, previous = ([r["ms"] for r in rows if str(r.get("v")) == v] for v in (versions[-1], versions[-2] if len(versions) > 1 else None))
    now, before = p95(current), p95(previous) if previous else None
    return {"count": len(current), "p95_ms": now, "over_budget": now > HOOK_BUDGET_MS, "previous_p95_ms": before,
            "regressed": before is not None and now > before * REGRESSION}


def hook_latency(rows: tuple | list) -> dict:
    timed = [r for r in rows if r["kind"] == "hook" and isinstance(r.get("hook"), str) and isinstance(r.get("ms"), (int, float))]
    return {"budget_ms": HOOK_BUDGET_MS, "hooks": {name: timing([r for r in timed if r["hook"] == name]) for name in sorted({r["hook"] for r in timed})}}


def feedback_view(feedback: list[dict], show_all: bool) -> list[dict]:
    """Entries with their id and resolved_by; only the open ones unless asked for all."""
    closed = {r["of"]: r.get("resolved_by") for r in feedback if r["kind"] == "resolution" and isinstance(r.get("of"), str)}
    entries = [{"id": record.feedback_id(f), "ts": f["ts"], "about": f.get("about"), "text": f["text"], "resolved_by": closed.get(record.feedback_id(f))}
               for f in feedback if f["kind"] == "feedback" and isinstance(f.get("text"), str)]
    return [e for e in entries if show_all or e["resolved_by"] is None][-TOP:]


def minutes(a: dict, b: dict) -> float:
    return round(seconds_between(a, b) / 60, 1)


def mission(rows: list[dict]) -> dict:
    """The owner's measures: how often a human steps in, how long agents wait on one, how often they are woken, how long a PR takes."""
    rows = sorted(rows, key=lambda r: r["ts"])
    in_fleet = [r for r in rows if isinstance(r.get("agent"), str)]
    human = [r for r in in_fleet if r.get("by") == "human"]
    blocked, since, opened = {}, {}, {}
    merged = {(who_of(r), r.get("url")): r.get("minutes") for r in in_fleet if r["kind"] == "merge"}  # GitHub's times win
    logged = {agent for agent, _ in merged}
    for r in in_fleet:
        agent = who_of(r)
        if r["kind"] == "status" and str(r.get("status")).startswith("blocked"):
            since.setdefault(agent, r)  # later saves of the same spell do not restart it
        elif agent in since and (r.get("by") == "human" or r["kind"] == "status"):
            blocked[agent] = round(blocked.get(agent, 0) + minutes(since.pop(agent), r), 1)
        if r["kind"] == "pr" and r.get("event") == "open":
            opened[agent] = r
        elif r["kind"] == "skill" and r.get("skill") == "sdlc:pr" and str(r.get("args", "")).startswith("done") and r.get("ok") is not False:
            start = opened.get(agent)
            url = start and start.get("url")
            if (agent, url) not in merged and not (url is None and agent in logged):  # a repeated `done` is the same merge
                merged[(agent, url)] = minutes(start, r) if start else None
    spans = [span for span in merged.values() if isinstance(span, (int, float))]
    wakes = Counter(who_of(r) for r in rows if r["kind"] == "intent" and r.get("by") == "fleet" and isinstance(r.get("agent"), str) and not r.get("text", "").startswith("You are"))
    return {"merged_prs": len(merged), "human_interventions": len(human),
            "interventions_per_merged_pr": round(len(human) / len(merged), 2) if merged else None,
            "blocked_on_human_minutes": blocked, "wakes_per_agent": dict(wakes),
            "pr_open_to_merge_minutes": {"median": round(statistics.median(spans), 1) if spans else None, "each": spans}}


def summary(rows: list[dict], feedback: list[dict], hooks: tuple | list = (), show_all: bool = False) -> dict:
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
        "mission": mission(rows),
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
    print(json.dumps({"days": days, **summary(rows, feedback, hooks, show_all="--all" in sys.argv[1:])}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
