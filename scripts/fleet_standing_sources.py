"""Where a standing agent reads reports from: a jsonl file, or one select against Postgres through psql, read-only. The
connection string is split into PG* variables, so it is in no argv, and no error line ever repeats any part of it."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import record
from fleet_standing_config import Jsonl, Source, SupabaseSql

NOTE_MAX = 2000
ROW_CAP = 5000
ADMINS = {"postgres", "service_role", "authenticator", "dashboard_user", "pgbouncer"}  # and every supabase_* role
BYTE_CAP = 20_000_000
ID_MAX = 64
SESSION = "-c default_transaction_read_only=on -c statement_timeout=30000"
ROLE_FIX = "create a role with SELECT on that one table or view and use its connection string"


class SourceError(Exception):
    pass


@dataclass(frozen=True)
class Report:
    id: str
    at: str
    target: str | None
    reason: str
    note: str
    fingerprint: str | None
    about: str = ""


def short(ident: str) -> str:
    """Ids become ledger keys and file names, so a long one is replaced by its hash."""
    return ident if len(ident) <= ID_MAX else hashlib.sha1(ident.encode()).hexdigest()


def report(row: dict, ident: str) -> Report:
    text = lambda key: None if row.get(key) is None else str(row[key])[:NOTE_MAX]
    return Report(short(ident), text("at") or text("ts") or "", text("target"), text("reason") or "feedback",
                  text("note") or text("text") or "", text("fingerprint"), text("about") or "")


def rows_of(text: str) -> list[dict]:
    rows = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue  # a concurrent append can leave a partial line
        if isinstance(row, dict):
            rows.append(row)
    return rows


def from_jsonl(source: Jsonl, root: Path) -> list[Report]:
    path = root / Path(source.path).expanduser()
    if not path.exists():
        return []
    try:
        if path.stat().st_size > BYTE_CAP:
            raise SourceError(f"the jsonl source is over {BYTE_CAP // 1_000_000} MB, nothing was read: rotate it")
        rows = rows_of(path.read_text(errors="replace"))
    except OSError as error:
        raise SourceError(f"the jsonl source could not be read ({type(error).__name__})") from error
    resolved = {r.get("of") for r in rows if r.get("kind") == "resolution"}
    found = [report(r, str(r["id"]) if r.get("id") is not None else record.feedback_id(r))
             for r in rows if r.get("kind", "feedback") == "feedback"]
    return [r for r in found if r.id not in resolved][-ROW_CAP:]  # an append log: the newest are last


def parts_of(source: SupabaseSql) -> tuple:
    """(url, port, user, host) of the connection string; refuses a missing, unreadable or admin one."""
    dsn = os.environ.get(source.dsn_env, "")
    if not dsn:
        raise SourceError(f"{source.dsn_env} is not set: {ROLE_FIX}, then export it for the poller (.sdlc/standing.env)")
    try:
        url = urlsplit(dsn)
        port, user, host = url.port or 5432, unquote(url.username or ""), url.hostname or ""
    except ValueError:
        url, port, user, host = None, 0, "", ""
    if url is None or url.scheme not in ("postgres", "postgresql") or not user or not host:
        raise SourceError(f"{source.dsn_env} is not a postgresql://user:password@host/database URL")
    role = user.split(".")[0]
    if role in ADMINS or role.startswith("supabase_"):
        raise SourceError(f"{source.dsn_env} logs in as an admin role, refused: {ROLE_FIX}")
    return url, port, user, host


def pg_env(source: SupabaseSql) -> dict:
    """The PG* variables for psql."""
    url, port, user, host = parts_of(source)
    mode = parse_qs(url.query).get("sslmode", ["require"])[0]
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("PG") and k != source.dsn_env}
    return {**inherited, "PGHOST": host, "PGPORT": str(port), "PGUSER": user, "PGPASSWORD": unquote(url.password or ""),
            "PGDATABASE": unquote(url.path.lstrip("/")) or "postgres", "PGSSLMODE": mode, "PGOPTIONS": SESSION, "PGCONNECT_TIMEOUT": "15"}


def from_sql(source: SupabaseSql, root: Path) -> list[Report]:
    env = pg_env(source)
    psql = shutil.which("psql")
    if not psql:
        raise SourceError("psql is not installed, nothing was read: install the Postgres client (brew install libpq) and put it on PATH")
    query = f"select row_to_json(r) from (\n{source.query}\n) r limit {ROW_CAP}"
    # said again inside the transaction: a pooler may drop the startup options
    bounds = ["-c", "set transaction read only", "-c", "set local statement_timeout=30000"]
    try:
        out = subprocess.run([psql, "-X", "-q", "-A", "-t", "-1", "-v", "ON_ERROR_STOP=1", *bounds, "-c", query], env=env, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SourceError(f"psql could not run ({type(error).__name__})") from error
    if out.returncode != 0:  # its message may repeat the host or user, so only the code is reported
        raise SourceError(f"psql exited {out.returncode}: check the role, the network and source.query by running psql yourself")
    return [report(r, str(r["id"])) for r in rows_of(out.stdout) if r.get("id") is not None]


def fetch(source: Source, root: Path) -> list[Report]:
    return from_jsonl(source, root) if isinstance(source, Jsonl) else from_sql(source, root)
