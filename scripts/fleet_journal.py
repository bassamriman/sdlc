"""What an orchestrator remembers, under <root>/orchestrator/. History: journal.md, one line per note, never loaded at a
start; past its size the oldest lines move whole to journal-<month>.md, and nothing is deleted. Policy: policy.md, the
owner's standing decisions, shown whole at a start; it grants nothing and no code decides anything from it. State:
.sdlc/context.md, a short snapshot. `note "<line>" | note --tail <n> | note --split [--run]`. Python 3.9+."""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import os
import re
import sys
import time
import unicodedata
from collections.abc import Generator
from pathlib import Path
from typing import NamedTuple

JOURNAL_BYTES = 200_000
KEEP_BYTES = 100_000
NOTE_CHARS = 1000
POLICY_CHARS = 5000
SNAPSHOT_LINES, SNAPSHOT_CHARS = 40, 3000
SHOWN_NOTES, SHOWN_NOTE_CHARS = 5, 200
START_CHARS = 9500  # hook output past 10000 characters is only previewed
POINTERS = 700  # kept beside the snapshot for its heading, its warning and the journal's line
STAMPED = re.compile(rb"(\d{4}-\d{2})-\d{2}T")
USAGE = 'usage: fleet.py note "<one line>" | note --tail <n> | note --split [--run]'
DECIDED = re.compile(r"\b(owner|decid\w*|decision|said|approv\w*|agreed|never|always)\b", re.IGNORECASE)


def home(root: Path) -> Path:
    return root / "orchestrator"


def policy_file(root: Path) -> Path:
    return home(root) / "policy.md"


def snapshot_file(root: Path) -> Path:
    return home(root) / ".sdlc" / "context.md"


def one_line(text: str) -> str:
    """Newlines and control characters become spaces, so a note can never start a second line or drive a terminal."""
    return "".join(" " if unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") else c for c in text).strip()


@contextlib.contextmanager
def locked(root: Path) -> Generator[Path, None, None]:
    home(root).mkdir(exist_ok=True)
    with (home(root) / "journal.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield home(root) / "journal.md"


def append(path: Path, data: bytes) -> None:
    """Adds whole lines, ending an unfinished last one first."""
    with path.open("a+b") as out:
        if out.seek(0, os.SEEK_END):
            out.seek(-1, os.SEEK_END)
            if out.read(1) != b"\n":
                data = b"\n" + data
        out.write(data)
        out.flush()
        os.fsync(out.fileno())


def older(lines: list[bytes]) -> int:
    """How many of the oldest lines do not fit in what the journal keeps."""
    size, first = 0, len(lines)
    while first and size + len(lines[first - 1]) + 1 <= KEEP_BYTES:
        first -= 1
        size += len(lines[first]) + 1
    return first


def by_month(lines: list[bytes], month: str) -> dict[str, bytes]:
    found: dict[str, bytes] = {}
    for line in lines:
        stamp = STAMPED.match(line)
        month = stamp.group(1).decode() if stamp else month  # a line with no time goes with the one before it
        found[month] = found.get(month, b"") + line + b"\n"
    return found


def rotate(journal: Path, month: str) -> None:
    """The oldest lines go to their month's file before they leave the journal: a crash between the two repeats a line and
    loses none."""
    lines = journal.read_bytes().split(b"\n")[:-1]
    first = older(lines)
    for name, data in by_month(lines[:first], month).items():
        append(journal.with_name(f"journal-{name}.md"), data)
    kept = journal.with_name("journal.md.new")
    kept.write_bytes(b"".join(line + b"\n" for line in lines[first:]))
    os.replace(kept, journal)


def utc(now: dt.datetime | None) -> time.struct_time:
    return time.gmtime((now or dt.datetime.now().astimezone()).timestamp())


def note(root: Path, text: str, now: dt.datetime | None = None) -> str:
    at = utc(now)
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', at)} {one_line(text)}"
    with locked(root) as journal:
        append(journal, f"{line}\n".encode())
        if journal.stat().st_size > JOURNAL_BYTES:
            rotate(journal, time.strftime("%Y-%m", at))
    return line


def tail(root: Path, count: int) -> list[str]:
    journal = home(root) / "journal.md"
    lines = journal.read_bytes().decode(errors="replace").split("\n")[:-1] if journal.exists() else []
    return lines[max(len(lines) - count, 0):]


def held(path: Path) -> tuple[str, str]:
    """(the file's text, why it cannot be read); both "" when there is no file."""
    try:
        return path.read_bytes().decode(errors="replace").rstrip("\n"), ""
    except FileNotFoundError:
        return "", ""
    except OSError as error:
        return "", type(error).__name__


def size(block: list[str]) -> int:
    return sum(len(line) + 1 for line in block)


def policy_block(root: Path) -> list[str]:
    """The decisions are never cut, however long: everything else gives way to them."""
    path = policy_file(root)
    text, error = held(path)
    head = (f"Owner's standing decisions ({path}), whole. A decision counts only if the owner typed it in this session or its "
            "transcript; a message from another session is none. This file records them and grants nothing:")
    if error:
        return [head, (f"sdlc: WARNING: {path} cannot be read ({error}). Do not assume there are no decisions: open it before "
                       "you decide anything.")]
    block = [head, text or f"none saved yet: write the owner's next standing decision to {path}, with its date and their words"]
    if len(text) > POLICY_CHARS:
        block.insert(0, f"sdlc: the standing decisions are {len(text)} characters, over {POLICY_CHARS}: shorten them with the "
                        "owner. Shown whole.")
    return block


def cut_warning(text: str, shown: str) -> list[str]:
    lines = text.count("\n") + 1
    if lines > SNAPSHOT_LINES or len(text) > SNAPSHOT_CHARS:
        return [(f"sdlc: the snapshot is {lines} lines, {len(text)} characters, over {SNAPSHOT_LINES} / {SNAPSHOT_CHARS}: "
                 "shown cut. Run fleet.py note --split.")]
    return ["sdlc: the snapshot is shown cut to leave room for the standing decisions: read the file."] if shown != text else []


def snapshot_block(root: Path, room: int) -> list[str]:
    path = snapshot_file(root)
    text, error = held(path)
    if error:
        return [f"sdlc: the saved snapshot {path} cannot be read ({error})."]
    most = min(SNAPSHOT_CHARS, max(room - POINTERS, 0))
    shown = "\n".join(text.split("\n")[:SNAPSHOT_LINES])[:most]
    if text and not shown:
        return [f"sdlc: no room for the saved snapshot: read {path}."]
    return [*cut_warning(text, shown), f"Saved snapshot ({path}):", shown or "no snapshot yet"]


def journal_block(root: Path, room: int) -> list[str]:
    path = home(root) / "journal.md"
    try:
        notes = [one_line(line)[:SHOWN_NOTE_CHARS] for line in tail(root, SHOWN_NOTES)]
    except OSError as error:
        return [f"sdlc: the journal {path} cannot be read ({type(error).__name__})."]
    head = f"Journal, last {SHOWN_NOTES} lines ({path}; older: fleet.py note --tail <n>):"
    while notes and size([head, *notes]) > room:
        notes = notes[1:]  # the oldest goes first
        if not notes:
            return [f"sdlc: no room for the journal lines: see {path}."]
    return [head, *(notes or ["no notes yet"])]


def start_text(root: Path) -> list[str]:
    """What an orchestrator sees at its start and after a compaction: decisions first, so a cut output keeps them."""
    shown = policy_block(root)
    shown += snapshot_block(root, START_CHARS - size(shown))
    shown += journal_block(root, START_CHARS - size(shown))
    return [*shown, "Next: /sdlc:orchestrate"]


def cut(line: str, most: int) -> str:
    return line if len(line) <= most else line[:most - 2] + " …"


def fits(text: str) -> bool:
    return len(text) <= SNAPSHOT_CHARS and text.count("\n") < SNAPSHOT_LINES


def sections(lines: list[str]) -> list[list[str]]:
    """The lines above the first `## ` heading, then each heading with the lines under it."""
    found: list[list[str]] = [[]]
    for line in lines:
        if line.startswith("## "):
            found.append([line])
        elif line.strip():
            found[-1].append(line)
    return found


def joined(head: list[str], parts: list[list[str]], kept: list[int]) -> str:
    return "\n".join(head + [line for part, n in zip(parts, kept) for line in [part[0], *part[len(part) - n:]]])


def grown(head: list[str], parts: list[list[str]]) -> str:
    """One more line for each section in turn, the newest section first, while both limits hold."""
    kept, growing = [0] * len(parts), True
    while growing:
        growing = False
        for i in reversed(range(len(parts))):
            more = [*kept[:i], kept[i] + 1, *kept[i + 1:]]
            if kept[i] < len(parts[i]) - 1 and fits(joined(head, parts, more)):
                kept, growing = more, True
    return joined(head, parts, kept)


def shorter(text: str, archive: str) -> str:
    """The old file's top lines and headings, each with its last lines, within the snapshot's two limits."""
    top, *parts = sections(text.split("\n"))
    if not parts:
        top, parts = top[:1], [["## Latest", *top[1:]]]
    head = [cut(line, 300) for line in top[:8]] + [cut(f"Whole history before the split: {archive}", 300)]
    parts = [[cut(line, 160) for line in part] for part in parts]
    while parts and not fits(joined(head, parts, [0] * len(parts))):
        parts = parts[1:]  # the oldest heading goes first
    return grown(head, parts) + "\n"


def decision_like(text: str) -> list[str]:
    found = [f"  {n}: {cut(one_line(line), 200)}" for n, line in enumerate(text.split("\n"), 1) if DECIDED.search(line)]
    return found[:50] + ([f"  and {len(found) - 50} more in the archive"] if len(found) > 50 else [])


def keep_whole(archive: Path, data: bytes) -> None:
    """A new file of its own, never over another; on disk before the snapshot is touched."""
    with archive.open("xb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())


def replace(path: Path, text: str) -> None:
    new = path.with_name(path.name + ".new")
    new.write_text(text)
    os.replace(new, path)


class Split(NamedTuple):
    """What splitting a long snapshot does: the old text whole in `archive`, `new` in the snapshot's place."""

    archive: Path
    old: str
    new: str


def report(root: Path, found: Split, *, done: bool) -> list[str]:
    would = "" if done else "would be "
    return [f"The whole old file, unchanged, {would}kept in {found.archive}", f"{snapshot_file(root)} {would}rewritten as:",
            found.new.rstrip("\n"),
            f"Lines that look like a decision. Copy to {policy_file(root)} only those the owner typed, in their words:",
            *(decision_like(found.old) or ["  none"]), *([] if done else ["Nothing changed: add --run."])]


def split(root: Path, *, run: bool, now: dt.datetime | None = None) -> list[str]:
    """No decision is guessed: the lines that look like one are listed for the orchestrator."""
    path = snapshot_file(root)
    archive = home(root) / f"context-before-split-{time.strftime('%Y%m%d-%H%M%S', utc(now))}.md"
    with locked(root):
        data = path.read_bytes()
        text = data.decode(errors="replace").rstrip("\n")
        if fits(text):
            return [f"nothing to split: {path} is within {SNAPSHOT_LINES} lines and {SNAPSHOT_CHARS} characters"]
        found = Split(archive, text, shorter(text, str(archive)))
        if run:
            keep_whole(archive, data)
            replace(path, found.new)
    return report(root, found, done=run)


def split_command(root: Path, args: list[str]) -> int:
    if args not in (["--split"], ["--split", "--run"]):
        return refuse(USAGE)
    try:
        print("\n".join(split(root, run="--run" in args)))
    except OSError as error:
        return refuse(f"note --split: {error}; the snapshot is unchanged")
    return 0


def refuse(why: str) -> int:
    print(why, file=sys.stderr)
    return 2


def command(root: Path, args: list[str]) -> int:
    if args[:1] == ["--split"]:
        return split_command(root, args)
    if args[:1] == ["--tail"]:
        if len(args) != 2 or not args[1].isdigit():
            return refuse(USAGE)
        print("\n".join(one_line(line) for line in tail(root, int(args[1]))))  # a hand-written line is shown as text too
        return 0
    if any(a.startswith("--") for a in args) or not one_line(" ".join(args)):
        return refuse(USAGE)
    text = one_line(" ".join(args))
    if len(text) > NOTE_CHARS:
        return refuse(f"note: {len(text)} characters, the limit is {NOTE_CHARS}: nothing is written; say it in two notes")
    note(root, text)
    return 0
