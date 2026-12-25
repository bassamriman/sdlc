#!/usr/bin/env python3
"""Opt-in, local-only usage log. Hook: reads one event on stdin. CLI: `on|off|status`, `feedback <text> [about]`, `resolve <id> --by <PR or commit>`. Always exits 0."""
from __future__ import annotations

import datetime as dt
import functools
import hashlib
import json
import os
import re
import shlex
import sys
from pathlib import Path

TRIVIAL = {"ls", "cat", "echo", "cd", "pwd", "head", "tail", "wc", "true", "false", "which", "env", "printenv"}
INTERPRETER, SCRIPT_EXT = re.compile(r"^(python[\d.]*|node|bash|sh|ruby)$"), (".py", ".sh", ".js", ".rb")
REDIRECT = re.compile(r"^(\d*[<>]|<<|&>)")
REDIRECT_OP = re.compile(r"^(\d*>>?|\d*<|&>>?)$")
WORD = re.compile(r"^[a-z][a-z-]{0,30}$")  # a subcommand looks like a verb; tokens, emails and hosts do not
INTENT_MAX, ARGS_MAX, TEXT_MAX = 280, 160, 2000


def data_dir() -> Path:
    """One place for the marker and the logs, whoever runs: hooks (which get CLAUDE_PLUGIN_DATA), the Bash tool and the shell (which do not)."""
    return Path(os.environ.get("SDLC_DATA_DIR") or Path.home() / ".local/share/sdlc")


def enabled() -> bool:
    return (data_dir() / "telemetry.on").exists()


def version() -> str:
    try:
        return json.loads((Path(__file__).resolve().parent.parent / ".claude-plugin/plugin.json").read_text()).get("version", "?")
    except (OSError, ValueError):
        return "?"


@functools.lru_cache(maxsize=None)
def commit_of(root: Path) -> str | None:
    """The checkout's HEAD, read from git's files: starting git would cost every hook more than the hook itself. None outside a checkout."""
    try:
        git = root / ".git"
        if git.is_file():  # a worktree: its refs live in the main repository
            git = (root / git.read_text().split(":", 1)[1].strip()).resolve()
        head = (git / "HEAD").read_text().strip()
        if not head.startswith("ref: "):
            return head[:12]
        common = (git / (git / "commondir").read_text().strip()) if (git / "commondir").exists() else git
        ref = head[5:]
        if (common / ref).exists():
            return (common / ref).read_text().strip()[:12]
        return next(line.split()[0][:12] for line in (common / "packed-refs").read_text().splitlines() if line.endswith(" " + ref))
    except (OSError, IndexError, StopIteration):
        return None


def append(record: dict, log: str = "usage") -> dict | None:
    if log == "usage" and not enabled():
        return None
    sha = commit_of(Path(__file__).resolve().parent.parent)
    stamped = {"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "v": version(), **({"sha": sha} if sha else {}), **record}
    data_dir().mkdir(parents=True, exist_ok=True)
    with (data_dir() / f"{log}.jsonl").open("a") as f:
        f.write(json.dumps(stamped) + "\n")
    return stamped


def feedback_id(row: dict) -> str:
    """Stable for any entry, old ones included: nothing is rewritten to give an entry an id."""
    return hashlib.sha1(f"{row.get('ts')}{row.get('text')}".encode()).hexdigest()[:8]


def tokens_of(command: str) -> list[str] | None:
    """Parse the first simple command. The heredoc cut comes first; when it leaves an unterminated quote
    (`git commit -m "$(cat <<EOF ...`), fall back to the separator split alone."""
    seps = lambda text: text.split("&&")[0].split("||")[0].split(";")[0].split("|")[0]
    for segment in (seps(command.split("<<")[0].split("\n")[0].replace("\\\n", " ")), seps(command)):
        try:
            return [t for t in shlex.split(segment) if "=" not in t or t.startswith("-")]
        except ValueError:
            continue
    return None


def signature(command: str) -> str | None:
    tokens = tokens_of(command)
    if not tokens or os.path.basename(tokens[0]) in TRIVIAL:
        return None
    binary = os.path.basename(tokens[0])
    rest = drop_redirects(tokens[1:])
    if INTERPRETER.match(binary):
        script = script_of(rest)
        if script:
            return f"{os.path.basename(script)} {subcommand(rest[rest.index(script) + 1:])}".strip()
    code = {"-c", "-e"} & set(rest) if INTERPRETER.match(binary) else set()
    return binary if code else f"{binary} {subcommand(rest)}".strip()


def script_of(rest: list[str]) -> str | None:
    for t in rest:
        if t in ("-m", "-c", "-e"):
            return None
        if t.endswith(SCRIPT_EXT):
            return t
    return None


def subcommand(rest: list[str]) -> str:
    """The first plain word that is not the value of a preceding flag, so `--token abc` never logs abc."""
    for i, t in enumerate(rest):
        if WORD.match(t) and not (i and rest[i - 1].startswith("-") and rest[i - 1] != "-m"):  # -m names a module, not data
            return t
    return ""


def drop_redirects(tokens: list[str]) -> list[str]:
    kept, skip = [], False
    for t in tokens:
        if skip:
            skip = False
        elif REDIRECT_OP.match(t):
            skip = True  # the target file follows as its own token
        elif not REDIRECT.match(t):
            kept.append(t)
    return kept


def plain(token: str) -> bool:
    return not token.startswith(("-", "/", ".", "~")) and "/" not in token


def outcome(event: dict) -> bool | None:
    """PostToolUse fires only for calls that succeeded; a failed call arrives as PostToolUseFailure, which is why none was ever logged."""
    if event.get("hook_event_name") == "PostToolUseFailure":
        return False
    response = event.get("tool_response")
    if not isinstance(response, dict):
        return None
    for key in ("exitCode", "exit_code", "returncode"):
        if key in response:
            return response[key] == 0
    return not (response.get("is_error") or response.get("interrupted"))


TYPED_SKILL = re.compile(r"(?:<command-name>|^)/(sdlc:[\w-]+)(?:</command-name>)?\s*(.*)", re.S)
# prompts that open this way were written by a machine; only what matches none of them is the owner's
AUTOMATED = {
    "Fleet:": "fleet", "Fleet orchestrator:": "fleet", "You are fleet agent ": "fleet", "You are the orchestrator of epic ": "fleet",
    "Fleet tick": "schedule", "Fleet hourly tick": "schedule", "Merge check": "schedule", "Scheduled ": "schedule",
    "[Cross-session ": "notice", "orchestrator to ": "peer", "You were restarted": "peer",
}


def from_prompt(base: dict, prompt: str) -> dict | None:
    """A typed /sdlc:<verb> counts as a skill use by the human; a prompt a machine sent is an intent `by` its origin; everything else is the human's."""
    typed = TYPED_SKILL.search(prompt)
    if typed:
        args = re.sub(r"</?command-[a-z]+>", " ", typed.group(2)).strip()
        return {**base, "kind": "skill", "by": "human", "skill": typed.group(1), "args": args[:ARGS_MAX], "ok": True}
    if not prompt or prompt.startswith("<"):
        return None
    origin = next((by for prefix, by in AUTOMATED.items() if prompt.startswith(prefix)), "human")
    return {**base, "kind": "intent", "by": origin, "text": prompt.replace("\n", " ")[:INTENT_MAX]}


def from_event(event: dict) -> dict | None:
    base = {"cwd": os.path.basename(event.get("cwd", "")), "sid": event.get("session_id"),
            **fleet_identity()}
    tool, tool_input = event.get("tool_name"), event.get("tool_input", {})
    import events  # events imports this module for the log itself
    if found := events.lifecycle(event):
        return {**base, **found}
    if event.get("hook_event_name") == "UserPromptSubmit":
        return from_prompt(base, event.get("prompt", "").strip())
    if tool == "Skill":
        return {**base, "kind": "skill", "by": "model", "skill": tool_input.get("skill"), "args": str(tool_input.get("args", ""))[:ARGS_MAX], "ok": outcome(event)}
    if tool == "Bash" and (sig := signature(tool_input.get("command", ""))):
        return {**base, "kind": "cmd", "by": "model", "sig": sig, "ok": outcome(event)}
    return None


def fleet_identity() -> dict:
    return {key: os.environ[env] for key, env in (("agent", "SDLC_AGENT_NAME"), ("epic", "SDLC_EPIC")) if os.environ.get(env)}


def on_status(status: str, pr: str) -> None:
    """An agent saved its status: the start and end of a blocked spell are what reflect measures."""
    append({"kind": "status", "status": status[:40], "pr": pr[:ARGS_MAX], "cwd": os.path.basename(os.getcwd()), **fleet_identity()})


def on_pr(url: str) -> None:
    append({"kind": "pr", "event": "open", "url": url, "cwd": os.path.basename(os.getcwd()), **fleet_identity()})


def switch_on(rest: list[str]) -> str:
    marker = data_dir() / "telemetry.on"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    return f"telemetry on, local only: {data_dir()}"


def switch_off(rest: list[str]) -> str:
    (data_dir() / "telemetry.on").unlink(missing_ok=True)
    return "telemetry off"


def feedback(rest: list[str]) -> str:
    if not rest:
        return "usage: feedback <text> [about]"
    row = append({"kind": "feedback", "by": "human", "text": rest[0][:TEXT_MAX], "about": rest[1] if len(rest) > 1 else None}, log="feedback")
    return f"feedback recorded as {feedback_id(row)}"


def resolve(rest: list[str]) -> str:
    """`resolve <id> --by <PR or commit>` closes a feedback entry by appending a resolution row; the entry itself is never edited."""
    rest = [a for a in rest if a != "--by"]
    if len(rest) < 2:
        return "usage: resolve <id> --by <PR url or commit>"
    path = data_dir() / "feedback.jsonl"
    rows = list(map(_load, path.read_text().splitlines() if path.exists() else []))
    known = {feedback_id(r) for r in rows if r.get("kind") == "feedback"}
    if rest[0] not in known:
        return f"no feedback entry {rest[0]}; ids are printed by reflect.py"
    if any(r.get("kind") == "resolution" and r.get("of") == rest[0] for r in rows):
        return f"feedback {rest[0]} is already resolved"
    append({"kind": "resolution", "by": "human", "of": rest[0], "resolved_by": rest[1][:ARGS_MAX]}, log="feedback")
    return f"feedback {rest[0]} resolved by {rest[1]}"


def _load(line: str) -> dict:
    try:
        row = json.loads(line)
    except ValueError:
        return {}
    return row if isinstance(row, dict) else {}


def status(rest: list[str]) -> str:
    return f"telemetry {'on' if enabled() else 'off'}; log dir {data_dir()}"


COMMANDS = {"on": switch_on, "off": switch_off, "feedback": feedback, "resolve": resolve}


def cli(argv: list[str]) -> int:
    print(COMMANDS.get(argv[0], status)(argv[1:]))
    return 0


def hook() -> int:
    event = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    if record := from_event(event):
        append(record)
    return 0


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]) if len(sys.argv) > 1 else hook())
