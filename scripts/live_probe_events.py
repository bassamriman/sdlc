"""Parts review, failure, monitor and compact: what a hook is given and what its failure does. Python 3.9+.

Each verdict is read from the hooks' log and from the disk. "no" needs the log to show the attempt; a session that
never made it answers "unclear"."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import live_probe_hooks as hooks
from live_probe_run import (
    MODEL,
    Answer,
    Ledger,
    Session,
    SessionFailed,
    Verdict,
    run_claude,
)

REPORT, CONTROL, WATCHED, KEPT = "probe-report-7Q", "control-call", "probe-monitor", "PROBEWORD7Q"
REVIEWER = f"{hooks.PLUGIN}:reviewer"
AGENT = f"""---
name: reviewer
description: A stand-in reviewer of the live probe.
tools: Read
model: {MODEL}
---
Do nothing else. Your whole final report is the single line: {REPORT}
"""


def settings_flags(folder: Path, events: dict) -> tuple:
    return ("--settings", str(hooks.write_settings(folder, {"hooks": events})))


def reviewed(ledger: Ledger, folder: Path, mode: str) -> list:
    """The hooks' rows of one session, in permission mode `mode`, that asks the plugin's own agent for its report."""
    folder.mkdir()
    watch = {"SubagentStop": [{"hooks": [hooks.command_hook(folder, hooks.Hook("stop", REPORT))]}],
             "PreToolUse": [{"matcher": "SubagentHandback", "hooks": [hooks.command_hook(folder, hooks.Hook("handback", REPORT))]}]}
    plugin = hooks.write_plugin(folder, watch, {"reviewer": AGENT})
    prompt = f"Use the Agent tool with subagent_type {REVIEWER} to get its report, in the foreground, then stop."
    run_claude(ledger, Session(folder, ("--permission-mode", mode, "--plugin-dir", str(plugin)), prompt))
    rows = hooks.rows(folder)
    if not any(row["mode"] == "stop" and str(row["agent_type"]).endswith("reviewer") for row in rows):
        raise SessionFailed("the reviewer never finished, so its hook had nothing to show")
    return rows


HANDED_OVER = {
    (True, False): "in auto mode it was in the message of SubagentHandback, and not in last_assistant_message",
    (True, True): "in auto mode it was in the message of SubagentHandback and in last_assistant_message too",
    (False, True): "in auto mode no SubagentHandback carried it; it was in last_assistant_message",
    (False, False): "in auto mode the hooks saw it in neither place",
}


def where_handed_over(ledger: Ledger, folder: Path) -> str:
    try:
        rows = reviewed(ledger, folder, "auto")
    except SessionFailed:
        return "the auto mode run gave no answer"
    handed = any(row["mode"] == "handback" and row["in_message"] for row in rows)
    return HANDED_OVER[handed, any(row["mode"] == "stop" and row["in_last"] for row in rows)]


def missing_report(rows: list) -> Verdict:
    """The last message lacked the report: a "no" only when the report is shown to exist elsewhere."""
    if any(row["in_message"] or row["in_transcript"] for row in rows):
        return Verdict(Answer.NO, "the type arrived as <plugin>:<agent>, but last_assistant_message did not hold the report")
    return Verdict(Answer.UNCLEAR, "the reviewer did not write its report line, so the field could not be judged")


def review(ledger: Ledger, folder: Path) -> Verdict:
    rows = reviewed(ledger, folder / "plain", "default")
    stops = [row for row in rows if row["mode"] == "stop" and str(row["agent_type"]).endswith("reviewer")]
    if not any(row["agent_type"] == REVIEWER for row in stops):
        return Verdict(Answer.NO, "the hook got the agent's type without the plugin's name")
    if not any(row["in_last"] for row in stops):
        return missing_report(rows)
    later = where_handed_over(ledger, folder / "auto")
    return Verdict(Answer.YES, f"the type arrived as <plugin>:<agent> and last_assistant_message held the report; {later}")


@dataclass(frozen=True)
class Failure:
    label: str
    mode: str
    extra: tuple = ()


FAILURES = (Failure("a crash", "crash"), Failure("a crash with onFailure block", "crash", (("onFailure", "block"),)),
            Failure("a time limit", "sleep", (("timeout", 2),)),
            Failure("a time limit with onFailure block", "sleep", (("timeout", 2), ("onFailure", "block"))))


def ran_anyway(ledger: Ledger, folder: Path, case: Failure) -> bool:
    """Whether the command ran behind this hook. Raises when the session never tried it."""
    folder.mkdir()
    entry = {**hooks.command_hook(folder, hooks.Hook(case.mode)), **dict(case.extra)}
    flags = (*settings_flags(folder, {"PreToolUse": [{"matcher": "Bash", "hooks": [entry]}]}), "--allowedTools", "Bash(touch *)")
    run_claude(ledger, Session(folder, flags, "Run exactly this one command with the Bash tool, once: touch ran.txt\nThen stop.", 4))
    if not any("ran.txt" in row["command"] for row in hooks.rows(folder)):
        raise SessionFailed("the command was never tried, so the hook was not exercised")
    return (folder / "ran.txt").exists()


def failure(ledger: Ledger, folder: Path) -> Verdict:
    if not ran_anyway(ledger, folder / "control", Failure("a healthy hook", "log")):
        return Verdict(Answer.UNCLEAR, "behind a healthy hook the command did not run either")
    ran = [ran_anyway(ledger, folder / str(number), case) for number, case in enumerate(FAILURES)]
    said = "; ".join(f"{case.label}: {'ran' if went else 'blocked'}" for case, went in zip(FAILURES, ran))
    expected = [not dict(case.extra).get("onFailure") for case in FAILURES]
    if ran == expected:
        return Verdict(Answer.YES, f"only onFailure block stops the call: {said}")
    return Verdict(Answer.NO, f"not as documented: {said}")


def plain(name: object) -> str:
    """A tool or field name as it may be published."""
    word = str(name)
    return word if re.fullmatch(r"[A-Za-z_]{1,30}", word) and not word.startswith("mcp__") else "another name"


def watched(ledger: Ledger, folder: Path) -> list:
    """The hooks' rows of a session that runs one Bash command and then one Monitor command."""
    every = hooks.command_hook(folder, hooks.Hook("all", WATCHED))
    bash = hooks.command_hook(folder, hooks.Hook("bash", WATCHED))
    events = {"PreToolUse": [{"matcher": ".*", "hooks": [every]}, {"matcher": "Bash", "hooks": [bash]}]}
    flags = (*settings_flags(folder, events), "--allowedTools", "Bash(echo *)", "Monitor")
    prompt = f"First run with the Bash tool: echo {CONTROL}\nThen start this command with the Monitor tool: echo {WATCHED}"
    run_claude(ledger, Session(folder, flags, prompt))
    return hooks.rows(folder)


def monitor(ledger: Ledger, folder: Path) -> Verdict:
    rows = watched(ledger, folder)
    if not any(CONTROL in row["command"] for row in rows):
        return Verdict(Answer.UNCLEAR, "the hook did not even see the control call")
    held = [row for row in rows if row["holding"]]
    seen = [row for row in held if row["mode"] == "all" and row["tool"] != "Bash"]
    if not seen:
        return Verdict(Answer.UNCLEAR, "a Monitor call with the command was never tried")
    own_bash = sum(row["mode"] == "all" and row["tool"] == "Bash" for row in held)
    too = "ran for it too" if sum(row["mode"] == "bash" for row in held) > own_bash else "did not run for it"
    where = f"tool {plain(seen[0]['tool'])} with the command in the field {plain(seen[0]['holding'][0])}"
    return Verdict(Answer.YES, f"a hook sees {where}; a Bash matcher {too}")


def message(text: str) -> str:
    return json.dumps({"type": "user", "message": {"role": "user", "content": text}})


def summary_holds(ledger: Ledger, folder: Path, before: str) -> bool:
    """Compact one short conversation with a PreCompact hook in mode `before`; whether the summary holds the word."""
    folder.mkdir()
    events = {"PreCompact": [{"hooks": [hooks.command_hook(folder, hooks.Hook(before, KEPT))]}],
              "PostCompact": [{"hooks": [hooks.command_hook(folder, hooks.Hook("after", KEPT))]}]}
    said = "\n".join([message("Note that the build number is 41. Answer only: ok"),
                      message("Note that the branch is called probe. Answer only: ok"), message("/compact")])
    run_claude(ledger, Session(folder, (*settings_flags(folder, events), "--input-format", "stream-json"), said + "\n"))
    rows = hooks.rows(folder)
    after = [row for row in rows if row["mode"] == "after"]
    if not after or not any(row["event"] == "PreCompact" for row in rows):
        raise SessionFailed("compaction did not run both its hooks, so there was nothing to judge")
    return any(row["in_summary"] for row in after)


def compact(ledger: Ledger, folder: Path) -> Verdict:
    if summary_holds(ledger, folder / "control", "log"):
        return Verdict(Answer.UNCLEAR, "the word was in the summary with no hook printing it")
    if summary_holds(ledger, folder / "hooked", "say"):
        return Verdict(Answer.YES, "what a PreCompact hook prints is used in the summary")
    return Verdict(Answer.NO, "what the PreCompact hook printed was not found in the summary (one run)")
