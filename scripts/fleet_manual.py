"""The wake entry points: a broadcast's, a message's, and `fleet.py wake` typed by a human or the orchestrator."""
from __future__ import annotations

import os
from pathlib import Path

import bus
import fleet_wakes
from fleet_core import active, held, refuse_held, retired
from fleet_launch import sync
from fleet_single import step
from fleet_sessions import WAKEABLE, session_name, session_state, wake_command, wake_now
from fleet_state import is_cleaned

FORCE = "--force-restart"


# what bus.py and notify.py send with --once
OWN_WORDS = ("Fleet: new message for you; act on it. Save only if your status changed.", "Fleet: an agent reported; run fleet.py orchestrate --run.")

LIVE = ("idle", "busy", "stuck", "waiting")


def force_refusal(root: Path, name: str) -> str | None:
    if os.environ.get("SDLC_AGENT_NAME") not in (None, "", bus.ORCHESTRATOR):
        return f"{FORCE} is for a human or the orchestrator: ask it on the bus"
    if session_state(root, name) not in LIVE:
        return f"{name} has no process to stop; `fleet.py wake {name} --run` resumes it"
    return None


def post_text(root: Path, name: str, text: str) -> None:
    """What was typed for a live session goes on the bus, under an agent's own name when an agent typed it. The orchestrator
    never reads its own outbox, so what a human or the orchestrator types to it is the owner's."""
    typed_by = os.environ.get("SDLC_AGENT_NAME")
    if typed_by in (None, "", bus.ORCHESTRATOR):
        typed_by = "owner" if name == bus.ORCHESTRATOR else bus.ORCHESTRATOR
    bus.send((root, typed_by), name, text)


def wake_unread(root: Path, name: str, text: str) -> bool:
    """Wake for the newest unread message, so a message, a broadcast and an orchestrate step give one wake between them."""
    key = fleet_wakes.unread_key(root, name)
    return wake_now(root, name, text, [key] if key else [])


def own_wake(root: Path, name: str, text: str) -> bool | None:
    """A wake the fleet sends itself reads the gate once it holds the lock, so a gate closed while it waited still holds.
    None when the gate or another step keeps it from being sent."""
    with step(root) as free:
        if not free or fleet_wakes.gated(root, "wake"):
            return None
        return wake_unread(root, name, text)


def wake_active(root: Path, *, run: bool) -> dict:
    """Wake every idle agent that is neither done nor retired; the message itself is already on the bus."""
    if run and fleet_wakes.gated(root, "wake"):
        return {"woken": []}  # the fleet's own wake after a message; the step lists what it holds back
    text = "Fleet: new broadcast, act on the message shown to you. Save only if your status changed."
    woken = []
    for name in (n for n in active(root) if session_state(root, n) in WAKEABLE):
        sent = own_wake(root, name, text) if run else True
        if sent is None:  # held lock or closed gate: the next one would only wait for the same
            break
        if sent:
            woken.append(name)
    return {"woken": woken}


def wake(root: Path, args: list[str]) -> int:
    if args and args[0] in retired(root):
        print(f"{args[0]} is retired; it is not woken")
        return 2
    if args and args[0] in held(root):
        return refuse_held(args[0])
    once = "--once" in args  # sent by the fleet itself: nothing to do when the message was already read or delivered
    if once and (not fleet_wakes.unread_key(root, args[0]) or fleet_wakes.gated(root, "wake")):
        return 0
    if args and is_cleaned(root, args[0]):
        print(bus.cleaned_advice(args[0]))
        return 2
    said = " ".join(a for a in args[1:] if a not in ("--run", "--once", FORCE))
    if once and said not in OWN_WORDS:
        said = ""  # anyone may deliver, so a delivery says nothing of the sender's own
    text = said or "Fleet: new messages, act on them and continue your brief."
    force = FORCE in args
    if force and (refused := force_refusal(root, args[0])):
        print(refused)
        return 2
    if "--run" in args:
        sync(root)
    command = wake_command(root, args[0], text)
    print(command or f"no session found named {session_name(root, args[0])}; launch it first")
    if "--run" in args and command:
        if force:
            return 0 if wake_now(root, args[0], text, force=True) else 1
        live = session_state(root, args[0]) in LIVE
        if live and said and not once:
            post_text(root, args[0], said)
            if line := fleet_wakes.ring(root, args[0]):
                print(line)
        woken = own_wake(root, args[0], text) if once else wake_now(root, args[0], text)
        if once and woken is None:
            return 0
        if live and not woken and not once:
            print(f"{args[0]} is live, so it was not stopped; it reads its messages at its next command or turn end. {FORCE} stops it.")
            return 0 if said else 1
        return 0 if woken else 1
    return 0 if command else 1
