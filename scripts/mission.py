"""The owner's measures, computed from usage rows: messages per merged PR, silent hours, stalls, blocked spells."""
from __future__ import annotations

import datetime as dt
import statistics
from collections import Counter

REPEATED_CHARS, REPEATED_TIMES = 40, 3  # the owner types 'yes' many times, and each one is a real message
PARTNER_MESSAGES = 40  # an agent the owner typed to more than this is a design chat, not supervision; never the orchestrator
SILENT = dt.timedelta(hours=1)
ORCHESTRATOR = "orchestrator"


def who_of(row: dict) -> str | None:
    """epic/agent for a fleet row, so two epics' agents of one name stay apart; the folder for any other session."""
    agent, epic = row.get("agent"), row.get("epic")
    if isinstance(agent, str):
        return f"{epic}/{agent}" if isinstance(epic, str) else agent
    return epic if isinstance(epic, str) else row.get("cwd") if isinstance(row.get("cwd"), str) else None


def moment(stamp: str) -> dt.datetime:
    return dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def minutes(span: dt.timedelta) -> float:
    return round(span.total_seconds() / 60, 1)


def ratio(count: float, over: float) -> float | None:
    return round(count / over, 2) if over else None


def repeated(rows: list[dict]) -> set:
    """(session, text) of long prompts sent word for word three times or more: a machine wrote them, whatever their wording."""
    seen = Counter((r.get("sid"), r.get("text")) for r in rows if r.get("kind") == "intent" and r.get("by") == "human")
    return {key for key, times in seen.items() if times >= REPEATED_TIMES and len(str(key[1])) >= REPEATED_CHARS}


def owner_rows(rows: list[dict]) -> list[dict]:
    """The rows the owner typed, prompts and verbs, in the order given."""
    machine = repeated(rows)
    return [r for r in rows if r.get("by") == "human" and not (r.get("kind") == "intent" and (r.get("sid"), r.get("text")) in machine)]


def merged_in(rows: list[dict], since: dt.datetime | None) -> dict:
    """url -> (merged at, row) for the merge rows of the window. A backfill row is dated like any other: by when it merged."""
    found = {}
    for r in rows:
        if r["kind"] != "merge":
            continue
        try:
            at = moment(r.get("merged_at") or r["ts"])
            if since is None or at >= since:
                found[str(r.get("url")).lower()] = (at, r)
        except (TypeError, ValueError, AttributeError):
            continue
    return found


def window(rows: list[dict], merges: dict, since: dt.datetime | None) -> tuple:
    """From `since` to now; without it, from the first thing seen to the last."""
    now = dt.datetime.now(dt.timezone.utc)
    if since:
        return since, now
    seen = [moment(r["ts"]) for r in rows] + [at for at, _ in merges.values()]
    return (min(seen), max(seen)) if seen else (now, now)


def logged_span(rows: list[dict], span: tuple) -> tuple:
    """The part of the window that was logged at all: before the first row, the owner's silence is unknown, not real."""
    start, end = span
    return (max(start, moment(rows[0]["ts"])) if rows else start), end


def typed_before(row: dict) -> bool:
    """Counted as the owner's before prompts had origins."""
    return row.get("by") in ("human", "notice", "peer") or (row.get("by") == "schedule" and str(row.get("text", "")).startswith("Scheduled "))


def old_definition(rows: list[dict], since: dt.datetime | None) -> float | None:
    """The previous computation, printed for one release: agent sessions only, what it took for the owner's, and a `pr done`
    run counted as a merge when no merge row covers it. Its merge rows come from the new sweep, so it is not exact."""
    in_fleet = [r for r in rows if isinstance(r.get("agent"), str)]
    merged = {(who_of(r), r.get("url")) for _, r in merged_in(in_fleet, since).values()}
    logged = {agent for agent, _ in merged}
    opened: dict = {}
    for r in in_fleet:
        if r["kind"] == "pr" and r.get("event") == "open":
            opened[who_of(r)] = r.get("url")
        elif r["kind"] == "skill" and r.get("skill") == "sdlc:pr" and str(r.get("args", "")).startswith("done") and r.get("ok") is not False:
            agent, url = who_of(r), opened.get(who_of(r))
            if not (url is None and agent in logged):
                merged.add((agent, url))
    return ratio(sum(1 for r in in_fleet if typed_before(r)), len(merged))


def messages(owner: list[dict], merged: int) -> dict:
    """Owner messages over merged PRs, three ways. A message without an agent name is counted and also shown apart."""
    agents = Counter(who_of(r) for r in owner if isinstance(r.get("agent"), str) and r["agent"] != ORCHESTRATOR)
    partners = {name: count for name, count in agents.items() if count > PARTNER_MESSAGES}
    build = sum(count for name, count in agents.items() if name not in partners)
    return {"owner_messages": len(owner), "unidentified_messages": sum(1 for r in owner if not isinstance(r.get("agent"), str)),
            "design_partners": partners,
            "messages_per_merged_pr": {"all messages": ratio(len(owner), merged),
                                       "without the partner chat": ratio(len(owner) - sum(partners.values()), merged),
                                       "to build agents only": ratio(build, merged)}}


def silent_hours(owner: list[dict], merges: dict, span: tuple) -> dict:
    """What merges while the owner says nothing for an hour or more, against what merges while they are there."""
    start, end = span
    merges = {url: (at, row) for url, (at, row) in merges.items() if at >= start}
    edges = [start, *(at for r in owner if start <= (at := moment(r["ts"])) <= end), end]
    quiet = [(a, b) for a, b in zip(edges, edges[1:]) if b - a >= SILENT]
    landed = sum(1 for at, _ in merges.values() if any(a <= at < b for a, b in quiet))
    hours = sum((b - a for a, b in quiet), dt.timedelta()) / SILENT
    return {"share_of_merges": ratio(landed, len(merges)), "merges_per_silent_hour": ratio(landed, hours),
            "merges_per_attended_hour": ratio(len(merges) - landed, (end - start) / SILENT - hours)}


def idle_gaps(rows: list[dict], end: dt.datetime) -> list:
    """For one fleet: the stretches with no command from any of its sessions while some agent was in progress."""
    working: set = set()
    last, gaps = end, []
    for r in (r for r in rows if r["kind"] in ("status", "cmd")):
        at, was = moment(r["ts"]), bool(working)
        if r["kind"] == "status":
            (working.add if str(r.get("status")).startswith("in-progress") else working.discard)(who_of(r))
        if was and (r["kind"] == "cmd" or not working):
            gaps.append(at - last)
        if not was or r["kind"] == "cmd":
            last = at
    return [*gaps, end - last] if working else gaps


def longest_idle(rows: list[dict], end: dt.datetime) -> float | None:
    fleets = {r["epic"] for r in rows if isinstance(r.get("epic"), str)}
    gaps = [gap for epic in fleets for gap in idle_gaps([r for r in rows if r.get("epic") == epic], end)]
    return minutes(max(gaps)) if gaps else None


def blocked_spells(rows: list[dict], owner: list[dict], end: dt.datetime) -> dict:
    """Who ended each blocked spell: the owner by typing to that agent, or the agent's own next status."""
    typed, since, ended = {id(r) for r in owner}, {}, []
    for r in (r for r in rows if isinstance(r.get("agent"), str)):
        agent = who_of(r)
        if r["kind"] == "status" and str(r.get("status")).startswith(("blocked", "waiting:owner")):  # both: nobody moves until the owner does
            since.setdefault(agent, moment(r["ts"]))  # later saves of the same spell do not restart it
        elif agent in since and (id(r) in typed or r["kind"] == "status"):
            ended.append(("ended by the owner" if id(r) in typed else "ended by the agent", moment(r["ts"]) - since.pop(agent)))
    ended += [("still open", end - start) for start in since.values()]
    return {how: {"spells": sum(1 for h, _ in ended if h == how), "minutes": minutes(sum((s for h, s in ended if h == how), dt.timedelta()))}
            for how in ("ended by the owner", "ended by the agent", "still open")}


def wakes_per_agent(rows: list[dict]) -> dict:
    return dict(Counter(who_of(r) for r in rows if r["kind"] == "intent" and r.get("by") == "fleet" and isinstance(r.get("agent"), str)
                        and not r.get("text", "").startswith("You are")))


def open_to_merge(merges: dict) -> dict:
    spans = [r["minutes"] for _, r in merges.values() if isinstance(r.get("minutes"), (int, float))]
    return {"median": round(statistics.median(spans), 1) if spans else None, "each": spans}


def mission(rows: list[dict], since: dt.datetime | None = None) -> dict:
    """How often the owner steps in per merged PR, and what happens while they do not."""
    rows = sorted(rows, key=lambda r: r["ts"])
    merges, owner = merged_in(rows, since), owner_rows(rows)
    span = window(rows, merges, since)
    counted = messages(owner, len(merges))
    counted["messages_per_merged_pr"]["old definition"] = old_definition(rows, since)
    return {"merged_prs": len(merges), "reverted_merges": sum(1 for _, r in merges.values() if r.get("revert")), **counted,
            "silent_hours": silent_hours(owner, merges, logged_span(rows, span)), "longest_no_command_minutes": longest_idle(rows, span[1]),
            "blocked_spells": blocked_spells(rows, owner, span[1]), "wakes_per_agent": wakes_per_agent(rows),
            "pr_open_to_merge_minutes": open_to_merge(merges)}
