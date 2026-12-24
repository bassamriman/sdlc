"""Why `fleet.py land` leaves a pull request to the owner: one line per reason, from the changed files and the draft flag."""
from __future__ import annotations

from typing import NamedTuple

import state as st
from scan import TEST_PATH


class Change(NamedTuple):
    """One entry of `git diff --name-status -M`: the status letter and the paths, the old one first for a rename."""
    status: str
    paths: tuple[str, ...]


def holds(changes: list[Change], *, draft: bool) -> list[str]:
    reasons = ["the PR is a draft"] if draft else []
    if any(st.DEFINITION in change.paths for change in changes):
        reasons.append(f"it changes {st.DEFINITION}")
    gone = [change.paths[0] for change in changes if change.status in "DR" and TEST_PATH.search(change.paths[0])]
    if gone:
        reasons.append(f"it deletes or renames a test file: {', '.join(gone)}")
    return reasons
