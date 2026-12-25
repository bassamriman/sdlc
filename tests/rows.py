"""Judge independent rows side by side. Each row is still its own real process with its own input and environment; only the
waiting overlaps. For rows that change nothing another row reads. Python 3.9+."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

WORKERS = 4


def each(judge: Callable[[Any], Any], rows: Iterable) -> list:
    """(row, what `judge` said of it) in row order; an error in any row is raised here."""
    rows = list(rows)
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        return list(zip(rows, pool.map(judge, rows)))
