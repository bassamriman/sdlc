"""The orchestrator's history: <root>/orchestrator/journal.md, one line per note, never loaded at a start. Past its size the
oldest lines move whole to journal-<month>.md; nothing is deleted. `note "<line>" | note --tail <n>`. Python 3.9+."""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import os
import re
import sys
import unicodedata
from collections.abc import Generator
from pathlib import Path

JOURNAL_BYTES = 200_000
KEEP_BYTES = 100_000
NOTE_CHARS = 1000
STAMPED = re.compile(rb"(\d{4}-\d{2})-\d{2}T")
USAGE = 'usage: fleet.py note "<one line>" | note --tail <n>'


def home(root: Path) -> Path:
    return root / "orchestrator"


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


def note(root: Path, text: str, now: dt.datetime | None = None) -> str:
    at = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    line = f"{at:%Y-%m-%dT%H:%M:%SZ} {one_line(text)}"
    with locked(root) as journal:
        append(journal, f"{line}\n".encode())
        if journal.stat().st_size > JOURNAL_BYTES:
            rotate(journal, f"{at:%Y-%m}")
    return line


def tail(root: Path, count: int) -> list[str]:
    journal = home(root) / "journal.md"
    lines = journal.read_bytes().decode(errors="replace").split("\n")[:-1] if journal.exists() else []
    return lines[max(len(lines) - count, 0):]


def refuse(why: str) -> int:
    print(why, file=sys.stderr)
    return 2


def command(root: Path, args: list[str]) -> int:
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
