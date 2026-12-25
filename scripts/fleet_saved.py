"""The one reading of an agent's saved **Status** line: its first word is the status, the rest its reason."""
from __future__ import annotations

import re
from typing import NamedTuple

import gates

WORDS = ("not-started", "in-progress", "blocked", "pr-open", "done")

LINE = re.compile(r"^\*\*Status(?::\*\*|\*\*:?)(.*)$", re.MULTILINE)

FIELD = re.compile(r"\s\*\*[A-Za-z][A-Za-z ]*(?::\*\*|\*\*:).*$")  # another field saved on the same line

WORD = re.compile(r"[A-Za-z]+(?:-[A-Za-z]+)*")

MARKUP = " \t*_`"


class Saved(NamedTuple):
    word: str  # one of WORDS, or "unknown"
    reason: str = ""
    gate: str | None = None  # from "blocked:<gate>"

    def line(self) -> str:
        """The word as it is passed on, keeping the gate form."""
        return f"{self.word}:{self.gate}" if self.gate else self.word


def status_of(value: str) -> Saved:
    """What a saved value means. Empty is in-progress; a first word not on the list is unknown, never done."""
    text = value.strip(MARKUP)
    if not text:
        return Saved("in-progress")
    found = WORD.match(text)
    word = found.group(0).lower() if found else ""
    if word not in WORDS:
        return Saved("unknown", text)
    rest = text[found.end():]
    if word == "blocked" and rest.startswith(":") and rest[1:].strip(MARKUP).lower() in gates.ACTIONS:
        return Saved(word, gate=rest[1:].strip(MARKUP).lower())
    return Saved(word, said(rest))


def said(rest: str) -> str:
    """The reason without what joined it to the word."""
    reason = rest.strip(MARKUP + ":,.;–—-")
    if reason.startswith("("):
        reason = reason[1:].removesuffix(")")
    return reason.strip()


def saved_in(context: str) -> Saved | None:
    """The status saved in a context.md; None when it has no status line."""
    found = LINE.search(context)
    return status_of(FIELD.sub("", found.group(1))) if found else None
