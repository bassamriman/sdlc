#!/usr/bin/env python3
"""Per-epic human gates. A fleet session reads them live from $SDLC_FLEET_ROOT/.sdlc/fleet.json, so a change applies at once; without that file they
come from SDLC_GATES ("push=auto,pr=auto,message=auto,commit=check"). Unset means every gate on."""
from __future__ import annotations

import json
import os
from pathlib import Path

# Outward or irreversible actions, each ask or auto. push, pr (create), merge, message, branch_delete are enforced by guard.py and isolate.py on the
# agent's own commands; launch, wake, retire, clone_delete (retire --delete-clone), cleanup (prune) and plugin_update (plugin --update --run) by guard.py on the orchestrator's fleet.py commands.
# Merge, clone_delete (both irreversible) and plugin_update (every fleet's code) ask by default.
ACTIONS = ("push", "pr", "merge", "message", "branch_delete", "launch", "wake", "retire", "clone_delete", "cleanup", "plugin_update")
DEFAULTS = {"commit": "check", **{a: "ask" for a in ACTIONS[:5]}, **{a: "auto" for a in ACTIONS[5:]}, "clone_delete": "ask", "diagram": "off", "record": "require", "review": "off", "trust": "ask",
            "plugin_update": "ask"}  # it changes the code of every fleet on the machine: only a line that names it opens it
STRICT = {**DEFAULTS, **{a: "ask" for a in ACTIONS}, "diagram": "require", "record": "require", "review": "require"}  # a misspelled value tightens to the strictest choice
AUTOPILOT = {**DEFAULTS, **{a: "auto" for a in ACTIONS}, "plugin_update": "ask", "review": "require"}  # nobody watches a PR in an unattended epic, so a review must precede it unless the epic says otherwise
VALUES = {"commit": {"check", "off"}, **{a: {"ask", "auto"} for a in ACTIONS}, "diagram": {"off", "require"}, "record": {"off", "require"}, "review": {"off", "require"}, "trust": {"ask", "off"}}


def parse(spec: str) -> dict:
    """Unknown keys and values fall back to the default: a typo must tighten, never loosen."""
    chosen = dict(pair.split("=", 1) for pair in spec.split(",") if "=" in pair)
    return {k: chosen[k] if chosen.get(k) in VALUES[k] else (STRICT[k] if k in chosen else v) for k, v in DEFAULTS.items()}


def live() -> dict | None:
    """The gates fleet.json says now; None outside a fleet or without the file. A file that cannot be read or understood is the strictest."""
    root = os.environ.get("SDLC_FLEET_ROOT")
    if not root:
        return None
    try:
        return parse(encode(json.loads((Path(root) / ".sdlc" / "fleet.json").read_text())))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, AttributeError):
        return dict(STRICT)


def current() -> dict:
    found = live()
    return parse(os.environ.get("SDLC_GATES", "")) if found is None else found


def agent_session() -> bool:
    """A fleet agent, not the orchestrator."""
    return bool(os.environ.get("SDLC_FLEET_ROOT")) and os.environ.get("SDLC_AGENT_NAME") not in (None, "", "orchestrator")


def merge_by(fleet: dict, root: Path) -> str:
    """Who merges an agent's PR. Unset: the orchestrator when the fleet has one, else the agent; any other word than agent is the orchestrator."""
    chosen = fleet.get("merge_by")
    if chosen is None and not (root / "orchestrator").is_dir():
        return "agent"
    return "agent" if chosen == "agent" else "orchestrator"


def live_merge_by() -> str:
    root = Path(os.environ["SDLC_FLEET_ROOT"])
    try:
        return merge_by(json.loads((root / ".sdlc" / "fleet.json").read_text()), root)
    except (OSError, ValueError, TypeError, AttributeError):
        return "orchestrator"


def current_of(fleet: dict) -> dict:
    return parse(encode(fleet))


def encode(fleet: dict) -> str:
    autopilot = fleet.get("autopilot", False)
    if isinstance(fleet.get("gates"), str) or not isinstance(autopilot, bool):  # "strict", or a value nobody can mean
        return ",".join(f"{k}={v}" for k, v in STRICT.items())
    base = AUTOPILOT if autopilot else DEFAULTS
    chosen = {**base, **fleet.get("gates", {})}
    return ",".join(f"{gate}={known(gate, chosen[gate])}" for gate in DEFAULTS)  # only listed names and values are ever joined


def known(gate: str, value) -> str:
    """The value when it is one of the gate's, else the strictest: what fleet.json holds never reaches the joined text."""
    return value if isinstance(value, str) and value in VALUES[gate] else STRICT[gate]


UNATTENDED = {"auto", "dontAsk", "bypassPermissions"}


def decision(mode: str | None, wanted: str) -> str:
    """In a mode nobody watches, a question would park the agent forever: it becomes a denial with the reason, never a prompt."""
    return "deny" if wanted == "ask" and mode in UNATTENDED else wanted


def unattended(mode: str | None) -> bool:
    """A fleet session in a mode nobody watches: its question would park it, or end it. Outside a fleet a human is there."""
    return mode in UNATTENDED and bool(os.environ.get("SDLC_AGENT_WORKSPACE") or os.environ.get("SDLC_FLEET_ROOT"))


def next_step(gate: str) -> str:
    state = Path(__file__).with_name("state.py")
    return (f"; the {gate} gate is ask and nobody answers prompts in this mode, so it is denied. Next: do not retry it or work around it; "
            f"run python3 {state} status blocked:{gate}, then end your turn (the orchestrator and the owner are told)")


def reason(mode: str | None, wanted: str, text: str) -> str:
    return text + "; nobody answers prompts in this mode, so it is denied: adapt, or message the orchestrator or the human" if decision(mode, wanted) != wanted else text
