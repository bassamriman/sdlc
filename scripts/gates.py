#!/usr/bin/env python3
"""Per-epic human gates, read from SDLC_GATES ("push=auto,pr=auto,message=auto,commit=check"). Unset means every gate on."""
from __future__ import annotations

import os

# Outward or irreversible actions, each ask or auto. push, pr (create), merge, message, branch_delete are enforced by guard.py and isolate.py on the
# agent's own commands; launch, wake, retire, clone_delete (retire --delete-clone) and cleanup (prune) by guard.py on the orchestrator's fleet.py commands.
# Defaults keep today's behaviour: only merge and clone_delete are new questions, because both are irreversible.
ACTIONS = ("push", "pr", "merge", "message", "branch_delete", "launch", "wake", "retire", "clone_delete", "cleanup")
DEFAULTS = {"commit": "check", **{a: "ask" for a in ACTIONS[:5]}, **{a: "auto" for a in ACTIONS[5:]}, "clone_delete": "ask", "diagram": "off", "record": "require", "review": "off", "trust": "ask"}
STRICT = {**DEFAULTS, **{a: "ask" for a in ACTIONS}, "diagram": "require", "record": "require", "review": "require"}  # a misspelled value tightens to the strictest choice
AUTOPILOT = {**DEFAULTS, **{a: "auto" for a in ACTIONS}, "review": "require"}  # nobody watches a PR in an unattended epic, so a review must precede it unless the epic says otherwise
VALUES = {"commit": {"check", "off"}, **{a: {"ask", "auto"} for a in ACTIONS}, "diagram": {"off", "require"}, "record": {"off", "require"}, "review": {"off", "require"}, "trust": {"ask", "off"}}


def parse(spec: str) -> dict:
    """Unknown keys and values fall back to the default: a typo must tighten, never loosen."""
    chosen = dict(pair.split("=", 1) for pair in spec.split(",") if "=" in pair)
    return {k: chosen[k] if chosen.get(k) in VALUES[k] else (STRICT[k] if k in chosen else v) for k, v in DEFAULTS.items()}


def current() -> dict:
    return parse(os.environ.get("SDLC_GATES", ""))


def encode(fleet: dict) -> str:
    if isinstance(fleet.get("gates"), str):  # the preset "strict"; any other word is a typo and tightens to it
        return ",".join(f"{k}={v}" for k, v in STRICT.items())
    base = AUTOPILOT if fleet.get("autopilot") else DEFAULTS
    return ",".join(f"{k}={v}" for k, v in parse(",".join(f"{k}={v}" for k, v in {**base, **fleet.get("gates", {})}.items())).items())


UNATTENDED = {"auto", "dontAsk", "bypassPermissions"}


def decision(mode: str | None, wanted: str) -> str:
    """In a mode nobody watches, a question would park the agent forever: it becomes a denial with the reason, never a prompt."""
    return "deny" if wanted == "ask" and mode in UNATTENDED else wanted


def reason(mode: str | None, wanted: str, text: str) -> str:
    return text + "; nobody answers prompts in this mode, so it is denied: adapt, or message the orchestrator or the human" if decision(mode, wanted) != wanted else text
