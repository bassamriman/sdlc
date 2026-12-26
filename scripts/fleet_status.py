"""One page that says how the fleet is doing, orchestrator/status.md and status.json, built from what is on disk so the
owner need not ask. Python 3.9+."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import re
import tempfile
from pathlib import Path

import bus
import drift
import events
import fleet_disk
import gates
from fleet_core import AGENT_NAME, PR_URL, _load, load_fleet, reaped_file, repo_dir
from fleet_saved import status_of
from fleet_state import agent_saved
from fleet_status_waits import capped, mtime, stamp, waiting
from fleet_waves import watcher_alive

STALE_NOTE = "If this time is more than 5 minutes old, the watcher is not running: fleet.py up --run"
MOST_MERGED = 10
MOST_AGENTS = 20
LONGEST_LINK = 200


class Page:
    """What the sections of one write share."""

    def __init__(self, root: Path, fleet: dict, now: dt.datetime, previous: dict):
        self.root, self.fleet, self.now, self.previous = root, fleet, now, previous
        self.seen = found if isinstance(found := previous.get("since"), dict) else {}
        self.since: dict = self.seen


def clock() -> dt.datetime:
    return dt.datetime.now().astimezone()


def waiting_lines(page: Page) -> list[str]:
    lines, page.since = waiting(page.root, page.fleet, page.now.timestamp(), page.seen)
    return lines


def link(url: object) -> str | None:
    """Only a pull request URL is shown: a saved field may hold any text."""
    return url if isinstance(url, str) and len(url) <= LONGEST_LINK and PR_URL.fullmatch(url) else None


def merge_rows(page: Page) -> list[dict] | None:
    """None when there is no list to read: that is not the same as nothing merged."""
    try:
        import merges  # here: the page is still written where this module is missing
    except ImportError:
        return None
    rows = merges.recent(page.root, hours=24)
    if not rows and not merges.read_ledger(page.root)["tips"]:
        return None  # no sweep has reached GitHub yet, so an empty list proves nothing
    return [{**row, "at": merges.moment(row["merged_at"]).timestamp(), "key": merges.key_of(str(row["url"]))} for row in rows]


def unswept(page: Page) -> list[str]:
    """One repository's tip says nothing about another's merges."""
    import merges

    tips = merges.read_ledger(page.root)["tips"]
    missing = any(source.key not in tips for source in merges.sources(page.root))
    return ["a repository has not been swept yet: merges may be missing"] if missing else []


def saved_prs(page: Page) -> dict[str, str]:
    """Which agent saved which PR: it names the author of a merge whose branch did not, as after a squash read from git."""
    import merges

    claims: dict = {}
    for agent in page.fleet["agents"]:
        with contextlib.suppress(Exception):  # one unreadable agent only stays unnamed
            if (pr := saved_pr(page, agent)) and (key := merges.key_of(pr)):
                claims.setdefault(key, []).append(agent["name"])
    return {key: names[0] for key, names in claims.items() if len(names) == 1}  # two claims name nobody


def merged_lines(page: Page) -> list[str]:
    rows = merge_rows(page)
    if rows is None:
        return ["the list of merges is not available yet"]
    lines, saved = [], saved_prs(page)
    for row in rows:
        named = str(row["agent"] or saved.get(row["key"]) or "")
        agent = named if AGENT_NAME.fullmatch(named) else "no agent"
        lines.append(f"- #{int(row['number'])} · {agent} · {stamp(row['at'])} · {link(row['url']) or 'no link'}")
    return capped(lines, MOST_MERGED) + unswept(page) or ["Nothing."]


LONGEST_REASON = 100
MARKUP = re.compile(r"[`<>\[\]()|]")
LINK = re.compile(r"\S*(?:\w:/+|www\.)\S*", re.IGNORECASE)  # applied after MARKUP, which could otherwise piece one together
WHOM = r"(?:\b(?:wait(?:s|ing)? (?:on|for)|needs?|ask(?:ed|ing)?|blocked (?:on|by)|pending|until)\b[^.;]{0,30}?\b(%s)\b|\b(%s)\b[^.;]{0,20}?\b(?:must|has to|needs to|to decide|to approve)\b)"


def saved_reason(context: Path) -> str:
    """The first line of why an agent saved itself blocked or waiting: the rest of its status line, a Reason line, else its first open
    question; "" when it saved none."""
    lines = context.read_text(errors="replace").splitlines() if context.exists() else []
    for pattern in (r"\*\*Status\*\*:\s*(?:blocked|waiting:[\w.-]*\w)\b[\s:,.(\u2013\u2014-]*(?![\s:,.(\u2013\u2014-])(.*)", r"\*\*(?:Reason|Blocked)\*\*:(.*)"):
        said = (found.group(1).strip() for line in lines if (found := re.match(pattern, line, re.IGNORECASE)))
        if reason := next((r for r in said if r and r not in gates.ACTIONS), ""):  # "blocked:push" names a gate, not a reason
            return reason
    asked = iter(lines)
    if any(line.startswith("## Open questions") for line in asked):
        first = next((line for line in asked if line.strip()), "")
        if first.startswith("- ") and first[2:].strip().lower().rstrip(".") != "none":
            return first[2:].strip()
    return ""


def waits_on(page: Page, name: str, reason: str) -> str | None:
    """Whom the saved text says it waits on; None when it does not say."""
    others = [a["name"] for a in page.fleet["agents"] if a["name"] != name]
    agent = "|".join(rf"agent {re.escape(o)}(?![\w-]|\.\w)" for o in others)  # web is not web-ui
    for who, words in (("the owner", "owner|human"), ("the orchestrator", "orchestrator"), (None, agent)):
        if words and (found := re.search(WHOM % (words, words), reason, re.IGNORECASE)):
            return who or (found.group(1) or found.group(2))
    return None


def blocked_note(page: Page, agent: dict) -> str:
    reason = saved_reason(repo_dir(page.root, agent) / ".sdlc" / "context.md")
    said = " ".join(LINK.sub("", MARKUP.sub("", "".join(c for c in reason if c.isprintable()))).split())
    if not said:
        return " · reason not saved"
    whom = None if shown_status(agent_saved(page.root, agent)).startswith("waiting:") else waits_on(page, agent["name"], said)  # the status names it
    tail = f" (waits on {whom})" if whom else ""
    return f" · reason: {said[:LONGEST_REASON - len(tail)].rstrip()}{tail}"


def shown_status(saved: str) -> str:
    """A status line is free text: only the known words reach the page."""
    return status_of(saved).line()  # the why is shown apart, cleaned


def saved_pr(page: Page, agent: dict) -> str | None:
    """The link the gh pr create hook saved; for a cleaned-away agent, the one kept when its folder went."""
    state = repo_dir(page.root, agent) / ".sdlc" / "state.json"
    if state.exists():
        return link(json.loads(state.read_text()).get("pr_url"))
    return link(_load(reaped_file(page.root), {}).get(agent["name"], {}).get("pr"))


def agent_line(page: Page, agent: dict, merged: set) -> str | None:
    """None for an agent that saved done: those share one line."""
    status, pr = shown_status(agent_saved(page.root, agent)), saved_pr(page, agent)
    if status == "done":
        return None
    at = mtime(repo_dir(page.root, agent) / ".sdlc" / "context.md")
    landed = ""
    if pr and merged:
        import merges

        landed = ", PR merged" if merges.key_of(pr) in merged else ""  # added, never instead: an old link may linger
    why = blocked_note(page, agent) if status == "blocked" or status.startswith("waiting:") else ""
    known = ("owner", "orchestrator", *(a["name"] for a in page.fleet["agents"]))
    if status.startswith("waiting:") and status.partition(":")[2] not in known:
        status = "unknown"  # the name is free text in the saved file
    return f"- {agent['name']}: saved {status}{landed} · {pr or 'no PR'} · saved {stamp(at) if at else 'unknown'}{why}"


def agent_lines(page: Page) -> list[str]:
    """Saved statuses, read from disk: asking GitHub what is true now would be a network call."""
    merged: set = set()
    with contextlib.suppress(Exception):  # the merged section reports it; these lines still stand on their own
        merged = {row["key"] for row in merge_rows(page) or []}
    lines, done = [], []
    for agent in page.fleet["agents"]:
        try:
            line = agent_line(page, agent, merged)
        except Exception as error:  # noqa: BLE001 - one unreadable agent must not hide the others
            line = f"- {agent['name']}: could not be read ({type(error).__name__})"
        (lines if line else done).append(line or agent["name"])
    together = [f"- done: {', '.join(done)}"] if done else []
    room = MOST_AGENTS - len(together)
    return capped(lines, room if len(lines) <= room else room - 1) + together or ["No agents."]


def health_lines(page: Page) -> list[str]:
    """Only what is true now. fleet_disk.warning is not asked: it uses up the alarm the watcher sends."""
    lines = []
    if pause := events.paused(page.root):
        since = dt.datetime.fromtimestamp(pause["since"]).strftime("%H:%M")
        lines.append(f"- wakes are paused since {since} ({pause['error']}); one session tries again at "
                     f"{dt.datetime.fromtimestamp(pause['next']).strftime('%H:%M')}")
    if not watcher_alive(page.root):
        lines.append("- the watcher is not running: fleet.py up --run")
    if behind := drift.line(Path(__file__).resolve().parent.parent):  # local refs only: it never fetches
        lines.append(f"- {behind}")
    free = fleet_disk.free_bytes(page.root)
    floor = fleet_disk.limit(page.fleet, "free_gb", fleet_disk.FREE_GB)
    if free is None:
        lines.append("- free disk space could not be read")
    elif free < floor * fleet_disk.WARN_FACTOR * fleet_disk.GB:
        lines.append(f"- free disk space is under {floor * fleet_disk.WARN_FACTOR:g} GB and launches stop under {floor:g} GB: fleet.py du")
    return lines or ["No problem seen."]


def sections() -> tuple:
    return (("waiting", "Waits on you", waiting_lines), ("merged", "Merged in the last 24 hours", merged_lines),
            ("agents", "Who does what", agent_lines), ("health", "Health", health_lines))


def section(build, page: Page) -> list[str]:
    try:
        return build(page)
    except (Exception, SystemExit) as error:  # noqa: BLE001 - one broken section must not cost the page; only the kind is shown
        return [f"could not be read ({type(error).__name__})"]


def replace(path: Path, text: str) -> None:
    """Through a temporary file of its own, so a reader never sees half a page and two writers never share one."""
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def render(now: dt.datetime, built: dict) -> str:
    blocks = [f"Checked at {now.strftime('%Y-%m-%d %H:%M:%S %Z')}\n{STALE_NOTE}"]
    blocks += ["\n".join([f"## {title}", *built[key]]) for key, title, _ in sections()]
    return "\n\n".join(blocks) + "\n"


def write(root: Path) -> bool:
    """Build both files; False when it could not. Never raises: the watcher calls this after every tick."""
    try:
        fleet = load_fleet(root)
        folder = root / bus.ORCHESTRATOR
        folder.mkdir(exist_ok=True)
        found = _load(folder / "status.json", {})
        previous = found if isinstance(found, dict) else {}
        page = Page(root, fleet, clock(), previous)
        built = {key: section(build, page) for key, _, build in sections()}
        checked = page.now.isoformat()
        changed = previous.get("changed_at") if previous.get("sections") == built else None
        said = {"checked_at": checked, "changed_at": changed or checked, "sections": built, "since": page.since}
        replace(folder / "status.json", json.dumps(said, indent=2))
        replace(folder / "status.md", render(page.now, built))
        return True
    except (Exception, SystemExit):  # noqa: BLE001 - the watcher calls this: it must never raise
        return False
