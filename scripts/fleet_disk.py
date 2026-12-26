"""Disk as a gate and a metric: what a fleet uses, the free space below which nothing is launched (fleet.json
limits.free_gb, default 20), the fleet's own cap (limits.disk_gb), and the rows telemetry keeps."""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import record
import test_leftovers
from fleet_clean import human
from fleet_core import _load, repo_dir
from fleet_deps import unused_keys

GB = 1024 ** 3
FREE_GB = 20
WARN_FACTOR = 1.5  # the owner hears about it while there is still room to act


def allocated(path: Path, seen: set, skip: set = frozenset()) -> int:
    """Bytes the tree occupies, each hard-linked file once; folders in skip are not walked."""
    total, stack = 0, [str(path)]
    while stack:
        try:
            entries = list(os.scandir(stack.pop()))
        except OSError:
            continue
        for entry in entries:
            if entry.path in skip:
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if entry.is_dir(follow_symlinks=False):
                stack.append(entry.path)
            elif (info.st_dev, info.st_ino) not in seen:
                seen.add((info.st_dev, info.st_ino))
                total += info.st_blocks * 512
    return total


def shared_copies(repo: Path) -> list[Path]:
    """Dependency folders in a workspace that came from a fleet install: copy-on-write, so they take no space of their own."""
    return [m.parent for pattern in ("*/.sdlc-deps-key", "*/*/.sdlc-deps-key") for m in repo.glob(pattern)]


def fleet_of(root: Path) -> dict:
    return _load(root / ".sdlc" / "fleet.json", {"name": root.name, "agents": []})


def du(root: Path) -> dict:
    seen: set = set()
    shared = {part: allocated(root / ".sdlc" / part, seen) for part in ("repos", "deps", "cache")}
    agents = {}
    for a in fleet_of(root)["agents"]:
        repo = repo_dir(root, a)
        copies = shared_copies(repo)
        own = allocated(root / a["name"], seen, {str(c) for c in copies})
        agents[a["name"]] = {"bytes": own, "size": human(own), "shared_deps_copies": len(copies)}
    total = sum(shared.values()) + sum(a["bytes"] for a in agents.values())
    free = free_bytes(root)
    return {"agents": agents, "shared": shared, "total_bytes": total, "total": human(total), "free": human(free) if free is not None else None,
            "reclaimable": {"unused_deps": sum(allocated(p, set()) for p in unused_keys(root)), "caches": shared["cache"]}}


def free_bytes(root: Path) -> int | None:
    try:
        return shutil.disk_usage(root).free
    except OSError:
        return None


def limit(fleet: dict, key: str, default):
    """The default when unset; a value that is not a number at or above zero also reads as the default, never as no limit."""
    value = fleet.get("limits", {}).get(key, default)
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else default


def refusal(root: Path) -> str | None:
    """Why nothing may be launched now, with what can be freed; None when there is room."""
    fleet, free = fleet_of(root), free_bytes(root)
    floor, cap = limit(fleet, "free_gb", FREE_GB), fleet.get("limits", {}).get("disk_gb")
    remedy = "see what can be freed with fleet.py du, fleet.py cleanup and fleet.py sweep, then launch again"
    if free is None:
        return f"launch refused: cannot read the free space under {root}"
    if free < floor * GB:
        return f"launch refused: {human(free)} free, under the {floor} GB floor (limits.free_gb); {remedy}{leftovers()}"
    if cap is None:
        return None
    total = du(root)["total_bytes"]
    if total >= limit(fleet, "disk_gb", 0) * GB:
        return f"launch refused: the fleet uses {human(total)}, its cap is limits.disk_gb={cap}; {remedy}"
    return None


def leftovers() -> str:
    """A second line, which the status page does not read. Named, never removed here: the folder is not the fleet's."""
    try:
        temp = tempfile.gettempdir()  # first use writes a file, which a full disk refuses
    except OSError:
        return ""
    count = len(test_leftovers.abandoned(Path(temp)))
    return f"\n{count} test folders left by killed runs are in {temp}, the next test run removes them" if count else ""


def warning(root: Path) -> str | None:
    """Said once when free space nears the floor; said again only after it recovered and fell again."""
    fleet, free = fleet_of(root), free_bytes(root)
    marker = root / "orchestrator" / "disk.warned"
    floor = limit(fleet, "free_gb", FREE_GB)
    if free is None or free >= floor * WARN_FACTOR * GB:
        marker.unlink(missing_ok=True)
        return None
    if marker.exists():
        return None
    marker.parent.mkdir(exist_ok=True)
    marker.write_text(str(free))
    return f"disk is getting tight: {human(free)} free, launches stop under {floor} GB; fleet.py du shows what the fleet uses."


def log_usage(root: Path) -> None:
    fleet = fleet_of(root)
    for name, row in du(root)["agents"].items():
        record.append({"kind": "disk", "epic": fleet.get("name"), "agent": name, "bytes": row["bytes"]})


def log_freed(root: Path, agent: str | None, size: int, what: str) -> None:
    record.append({"kind": "freed", "epic": fleet_of(root).get("name"), "agent": agent, "bytes": size, "what": what})
