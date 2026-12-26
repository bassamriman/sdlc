#!/usr/bin/env python3
"""Fleet reporting, mechanical not remembered. PostToolUse(Edit|Write): when an agent rewrites .sdlc/context.md, post its status
line to the orchestrator. Library: notify(text) posts to the orchestrator's inbox and wakes it when idle. Inert outside a fleet."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import bus
import record
import state
from fleet_saved import saved_in

STATUS = re.compile(r"\*\*(Status|PR)\*\*:?[ \t]*([^*\n]+)")


def fields_of(context: str) -> dict:
    """The Status and PR a context.md says, the status read as the fleet reads it."""
    fields = dict(STATUS.findall(context))
    if said := saved_in(context):
        fields["Status"] = f"{said.line()} - {said.reason}" if said.reason else said.line()
    return fields


def wake_orchestrator(root: Path) -> None:
    """Detached, so a hook never waits on claude; only when the orchestrator is idle (a busy one sees the nudge next turn)."""
    import fleet  # 1,000 lines that only a fleet's wake needs

    if fleet.session_state(root, bus.ORCHESTRATOR) not in fleet.WAKEABLE:
        return
    text = "Fleet: an agent reported; run fleet.py orchestrate --run."
    subprocess.Popen([sys.executable, str(Path(__file__).with_name("fleet.py")), "wake", bus.ORCHESTRATOR, text, "--once", "--run"],
                     cwd=root, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def ring_orchestrator() -> str | None:
    """The line asking this session to deliver to an idle orchestrator itself, before the detached wake looks."""
    try:
        import fleet_wakes

        return fleet_wakes.ring(bus.identity()[0], bus.ORCHESTRATOR)
    except Exception:  # the fleet wake still runs
        return None


def clone_head() -> str:
    """The commit of the agent's clone, the workspace or its child that is a repository; empty without one."""
    workspace = Path(os.environ["SDLC_AGENT_WORKSPACE"])
    folders = (workspace, *sorted(workspace.iterdir())) if workspace.is_dir() else ()
    repo = next((p for p in folders if (p / ".git").exists()), None)
    return (state.head_sha(str(repo)) or "") if repo else ""


def notify(text: str, ring: list | None = None) -> bool:
    if not os.environ.get("SDLC_FLEET_ROOT") or not os.environ.get("SDLC_AGENT_WORKSPACE"):
        return False
    root, me = bus.identity()
    if me == bus.ORCHESTRATOR:
        return False
    last = root / me / "status-told"
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "")  # a new session, as after a reset, reports again
    news = text.startswith("status ")
    report = f"{clone_head()}\n{text}" if news else ""  # a new commit is news: a reworked PR is saved pr-open again
    told_by, _, told = last.read_text().partition("\n") if last.exists() else ("", "", "")
    if news and told == report and (not session or not told_by or told_by == session):
        return False  # the same word, reason, PR and commit as the last report: nothing to send and nobody to wake
    bus.send((root, me), bus.ORCHESTRATOR, text)
    if news:
        last.write_text(f"{session}\n{report}")
    if ring is not None and (line := ring_orchestrator()):
        ring.append(line)
    wake_orchestrator(root)
    return True


def gate_blocked(gate: str, what: str) -> None:
    """A gate refused an unattended session: tell the orchestrator and the owner once per refused action. Never raises: the refusal stands."""
    if not os.environ.get("SDLC_FLEET_ROOT"):
        return
    try:
        import fleet_watch  # only a refusal needs it

        root, me = bus.identity()
        marker = root / me / "gates-told"
        key = f"{gate}:{hashlib.sha1(what.encode()).hexdigest()[:12]}"
        told = marker.read_text().split() if marker.exists() else []
        if key in told:
            return
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("\n".join(told + [key]))
        remedy = (f"Do it yourself, or set gates.{gate} to auto in fleet.json and run fleet.py sync." if gate != "trust"
                  else "Only the owner can grant trust, in their own terminal: fleet.py trust --run.")
        text = f"{me} is stopped at the {gate} gate (ask, nobody attached): {what[:160]}. {remedy}"
        on_the_bus = notify(text) or me == bus.ORCHESTRATOR  # sent once; the orchestrator's own refusal stays off its bus
        (fleet_watch.log_for_owner if on_the_bus else fleet_watch.tell_owner)(root, text)
    except Exception as exc:
        print(f"sdlc: the gate refusal could not be reported ({exc})", file=sys.stderr)


def main() -> int:
    event = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    path = event.get("tool_input", {}).get("file_path", "")
    if not path.endswith("/.sdlc/context.md") or not os.path.isfile(path):
        return 0
    fields = fields_of(open(path, encoding="utf-8", errors="replace").read())
    if fields.get("Status"):
        try:
            record.on_status(fields["Status"].strip(), fields.get("PR", "none").strip())
        except Exception:  # telemetry never breaks the report
            pass
    ring: list = []
    if fields.get("Status") and notify(f"status {fields['Status'].strip()}; pr {fields.get('PR', 'none').strip()}", ring):
        context = "\n".join(["sdlc fleet: status reported to the orchestrator."] + ring)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": context}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
