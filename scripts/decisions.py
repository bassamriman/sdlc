"""Questions that wait for the owner, in one place. Python 3.9+."""
from __future__ import annotations

import re

MARKUP = re.compile(r"[`*<>\[\]()|]")
LINK = re.compile(r"\S*(?:\w:/+|www\.)\S*", re.IGNORECASE)  # applied after MARKUP, which could otherwise piece one together


def clean(text: str, longest: int) -> str:
    """Words a session wrote, as they may be shown to the owner: one line, no markup, no link."""
    plain = LINK.sub("", MARKUP.sub("", "".join(c if c.isprintable() else " " for c in text)))
    return " ".join(plain.split())[:longest].rstrip()
