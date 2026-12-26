"""The owner's measures, computed from usage rows: messages per merged PR, silent hours, stalls, blocked spells."""
from __future__ import annotations

import datetime as dt
import statistics
from collections import Counter
from typing import NamedTuple

from followups import WINDOW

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


ENOUGH = 0.8  # of a period's merges must carry the line before the declared number says anything
LINES = 5  # rule B
UNREAD = 0.2  # of the possible repairers; over it a share says too little


class Method(NamedTuple):
    """One way of saying what a merge repaired: the followup field it reads, and the fewest lines that count."""
    field: str
    failed: str  # the followup field that says this reading failed
    lines: int = 0

    def said(self, row: dict) -> list | None:
        found = row.get(self.field)
        return None if found is None else [e for e in found if not self.lines or e.get("lines", 0) >= self.lines]


DECLARED, ESTIMATE = Method("repairs", "unread_record"), Method("candidates", "unknown", LINES)


class Seen(NamedTuple):
    merged: dict  # url -> merged at
    read: dict  # url -> followup row
    now: dt.datetime

    def period(self, start: dt.datetime | None, end: dt.datetime) -> list[str]:
        return [u for u, at in self.merged.items() if (start is None or at >= start) and at <= end]


def read_twice(old: dict, new: dict) -> dict:
    """Two epics on one repository each read a merge: what one of them could not read never erases what the other did."""
    kept = {m.field: old[m.field] for m in (DECLARED, ESTIMATE) if new.get(m.field) is None and old.get(m.field) is not None}
    return {**new, **kept}


def seen_in(rows: list[dict], now: dt.datetime) -> Seen:
    merged, read = {}, {}
    for row in rows:
        try:
            if row.get("kind") == "merge":
                merged[str(row["url"]).lower()] = moment(row.get("merged_at") or row["ts"])
            elif row.get("kind") == "followup":
                url = str(row["url"]).lower()
                read[url] = read_twice(read.get(url, {}), row)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return Seen(merged, read, now)


def repaired(seen: Seen, method: Method) -> set:
    """The merges some later merge repaired within the 14 days."""
    return {str(entry["url"]).lower() for row in seen.read.values() for entry in method.said(row) or []
            if entry.get("hours", 0) <= WINDOW / dt.timedelta(hours=1)}


def unread(row: dict | None, method: Method) -> bool:
    return row is None or (method.failed in row and row.get(method.field) is None)


def repairers(seen: Seen, url: str) -> list[str]:
    """The merges that could have repaired this one: its repository's, in the 14 days after it."""
    repository, at = url.rsplit("/", 1)[0], seen.merged[url]
    return [u for u, then in seen.merged.items() if u != url and u.rsplit("/", 1)[0] == repository and dt.timedelta() <= then - at <= WINDOW]


def figure(seen: Seen, period: list[str], method: Method) -> dict:
    """Over merges that had their 14 days, none left out. An unread repairer can only add repairs: the count is a floor."""
    hit = repaired(seen, method) & set(period)
    possible = {later for url in period for later in repairers(seen, url)}
    missing = {u for u in possible if unread(seen.read.get(u), method)}
    floor = bool(missing) or any(unread(seen.read.get(u), method) for u in set(period) - hit)
    found = {"count": len(hit), "of": len(period), "share": ratio(len(hit), len(period)), "unread": len(missing), "at_least": floor}
    return {**found, "share": None, "judge": "too many unread to judge"} if len(missing) > UNREAD * len(possible) else found


def saying(seen: Seen, period: list[str]) -> list[dict]:
    """The rows of the merges that could say the period was repaired: cover is theirs, not the judged merges'."""
    return [seen.read.get(u, {}) for u in sorted({later for url in period for later in repairers(seen, url)})]


def cover(rows: list[dict]) -> dict:
    return {"declared": sum(1 for r in rows if r.get("repairs") is not None), "merges": len(rows)}


def enough(covered: dict) -> bool:
    return covered["declared"] >= ENOUGH * covered["merges"]


def declared_figure(seen: Seen, period: list[str]) -> dict:
    rows = saying(seen, period)
    covered = cover(rows)
    found = figure(seen, period, DECLARED)
    if rows and not covered["declared"]:
        found["share"] = None
    return {**({} if enough(covered) else {"judge": "too few declared to judge"}), **found, "cover": covered,
            "unreadable": sum(len(r.get("unreadable") or []) for r in rows),
            "none declared, lines say otherwise": sum(1 for r in rows if r.get("repairs") == [] and r.get("candidates"))}


def followed_by_a_fix(rows: list[dict], since: dt.datetime | None = None, now: dt.datetime | None = None) -> dict:
    """Declared, and apart from it what changed lines suggest, for a window's length of merges ending 14 days ago."""
    seen = seen_in(rows, now or dt.datetime.now(dt.timezone.utc))
    end = seen.now - WINDOW
    start = end - (seen.now - since) if since else None
    period = seen.period(start, end)
    young = [u for u, at in seen.merged.items() if end < at <= seen.now]
    declared, estimate = declared_figure(seen, period), figure(seen, period, ESTIMATE)
    for found, method in ((declared, DECLARED), (estimate, ESTIMATE)):
        found["too_young"] = {"merges": len(young), "already repaired": len(repaired(seen, method) & set(young))}
    if start and since:
        before = [u for u in seen.period(start - (seen.now - since), start) if u not in period]
        estimate["previous"] = figure(seen, before, ESTIMATE)
        both = enough(declared["cover"]) and enough(cover(saying(seen, before)))
        declared["previous"] = figure(seen, before, DECLARED) if both else "not compared until both periods are declared"
    return {"from": start.date().isoformat() if start else None, "to": end.date().isoformat(), "declared": declared,
            "estimate by rule B": estimate, "read_as_history": sum(1 for u in period if seen.read.get(u, {}).get("history"))}


def mission(rows: list[dict], since: dt.datetime | None = None, merge_rows: list[dict] | None = None) -> dict:
    """How often the owner steps in per merged PR, and what happens meanwhile. `merge_rows` reaches further back."""
    rows = sorted(rows, key=lambda r: r["ts"])
    merges, owner = merged_in(rows, since), owner_rows(rows)
    span = window(rows, merges, since)
    counted = messages(owner, len(merges))
    counted["messages_per_merged_pr"]["old definition"] = old_definition(rows, since)
    return {"merged_prs": len(merges), "reverted_merges": sum(1 for _, r in merges.values() if r.get("revert")), **counted,
            "silent_hours": silent_hours(owner, merges, logged_span(rows, span)), "longest_no_command_minutes": longest_idle(rows, span[1]),
            "blocked_spells": blocked_spells(rows, owner, span[1]), "wakes_per_agent": wakes_per_agent(rows),
            "pr_open_to_merge_minutes": open_to_merge(merges),
            "followed_by_a_fix": followed_by_a_fix(rows if merge_rows is None else merge_rows, since)}
