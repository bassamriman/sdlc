"""Standing agents: the "standing" array of fleet.json, parsed once into typed values. An entry that does not parse is skipped
with a reason that never repeats what the source holds; a gate that does not parse is the strict one."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Union

NAME = re.compile(r"^[\w-]+$")
ENV_NAME = re.compile(r"^[A-Za-z_]\w*$")
RESERVED = {"orchestrator", "resources"}
DSN_ENV = "FEEDBACK_DB_URL"


@dataclass(frozen=True)
class Jsonl:
    path: str


@dataclass(frozen=True)
class SupabaseSql:
    dsn_env: str
    query: str


Source = Union[Jsonl, SupabaseSql]  # noqa: UP007 (evaluated at runtime on 3.9)


@dataclass(frozen=True)
class Limits:
    workers: int = 1
    open_prs: int = 3
    items_per_day: int = 20
    usd_per_day: float | None = None


@dataclass(frozen=True)
class Standing:
    name: str
    repo: str
    source: Source
    poll_seconds: int
    batch: int
    rubric: str
    fix: tuple
    write_back: str
    limits: Limits
    merge: str
    review: bool
    model: str


class Invalid(ValueError):
    pass


def positive(value, what: str) -> int:
    if type(value) is not int or value < 1:
        raise Invalid(f"{what} must be a whole number of at least 1")
    return value


def one_select(query) -> str:
    text = str(query or "").strip().rstrip(";").strip()
    if not re.match(r"(?i)select\b", text) or ";" in text:
        raise Invalid("source.query must be one statement that starts with select")
    return text


def source_of(spec) -> Source:
    kind = spec.get("type") if isinstance(spec, dict) else None
    if kind == "jsonl" and spec.get("path"):
        return Jsonl(str(spec["path"]))
    if kind == "supabase-sql":
        env = str(spec.get("dsn_env") or DSN_ENV)
        if not ENV_NAME.match(env):
            raise Invalid("source.dsn_env must be the name of an environment variable, never the connection string")
        return SupabaseSql(env, one_select(spec.get("query")))
    raise Invalid('source.type must be "jsonl" (with a path) or "supabase-sql" (with a query)')


def limits_of(spec: dict) -> Limits:
    whole = {k: positive(spec[k], f"limits.{k}") for k in ("workers", "open_prs", "items_per_day") if k in spec}
    spend = spec.get("usd_per_day")
    if spend is not None and not (isinstance(spend, (int, float)) and spend > 0):
        raise Invalid("limits.usd_per_day must be a positive number")
    return Limits(usd_per_day=spend, **whole)


def entry(spec: dict, taken: set) -> Standing:
    name = str(spec.get("name", ""))
    if not NAME.match(name) or name in RESERVED or name in taken:
        raise Invalid("name must be letters, digits, '_' or '-', and not used by another agent")
    if not spec.get("repo"):
        raise Invalid("repo is required")
    return Standing(
        name=name, repo=str(spec["repo"]), source=source_of(spec.get("source")),
        poll_seconds=positive(spec.get("poll_seconds", 300), "poll_seconds"), batch=positive(spec.get("batch", 10), "batch"),
        rubric=str(spec.get("rubric", "")), fix=tuple(str(r) for r in spec.get("fix", [])), write_back=str(spec.get("write_back", "")),
        limits=limits_of(spec.get("limits", {})), merge="auto" if spec.get("gates", {}).get("merge") == "auto" else "ask",
        review=spec.get("review", True) is not False, model=str(spec.get("model", "sonnet")))


def names(fleet: dict) -> list[str]:
    """The standing agents there are: a refused entry is nobody, so it cannot shadow an epic agent."""
    return [agent.name for agent in parse(fleet)[0]]


def parse(fleet: dict) -> tuple[list[Standing], list[str]]:
    """(valid standing agents, one line per refused entry)."""
    found, errors = [], []
    taken = {a.get("name") for a in fleet.get("agents", [])}
    for i, spec in enumerate(fleet.get("standing", [])):
        try:
            found.append(entry(spec, taken))
            taken.add(found[-1].name)
        except Invalid as why:
            errors.append(f"standing[{i}]: {why}")
        except (AttributeError, TypeError):
            errors.append(f"standing[{i}]: not an object of the documented shape")
    return found, errors
