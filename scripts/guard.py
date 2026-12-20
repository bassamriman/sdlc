#!/usr/bin/env python3
"""PreToolUse(Bash): commit only after a green check on this exact tree; ask before push, PR creation or merge, and branch delete (local or remote); deny bare force-push.

The commit gate fails closed: a crash exits 2, and hooks.json sets onFailure=block for timeouts."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import gates
import isolate
import state as st

VALUE = r"""(?:[^\s"']|"[^"]*"|'[^']*')+"""
AT_COMMAND = r"(?:^|[;&|(\n]\s*|\b(?:then|do|sudo|exec|command|env)\s+)(?:\w+=\S*\s+)*"  # command position only: not text inside a quoted grep pattern
GIT = AT_COMMAND + rf"git\b(?:\s+(?:-C|-c|--git-dir|--work-tree)\s+{VALUE}|\s+-\S+)*\s+"
COMMIT = re.compile(GIT + r"commit(?![\w-])")
PUSH = re.compile(GIT + r"push\b(?P<rest>[^|&;]*)")
BRANCH_DELETE = re.compile(GIT + r"branch\b[^|&;]*\s(-d|-D|--delete)\b")
REMOTE_DELETE = re.compile(r"(^|\s)(--delete|-d|:\S+)(\s|$)")
PR_ACTION = re.compile(AT_COMMAND + r"gh\b(?:\s+(?:-R|--repo)\s+\S+|\s+-\S+)*\s+pr\s+(?P<verb>create|new|merge)\b")  # new is gh's alias of create
OTHER_HEAD = re.compile(r"(^|\s)(-H|--head)(\s|=|$)")
MOVES_HEAD = re.compile(GIT + r"(commit|merge|rebase|reset|cherry-pick|am|pull|checkout|switch|revert)(?![\w-])|(^|[;&|(\n]\s*)cd\s")
FORCE = re.compile(r"(^|\s)(--force|-[a-zA-Z]*f[a-zA-Z]*|\+\S+)(\s|$)")
FLEET = re.compile(AT_COMMAND + r"""(?:\S*python[\d.]*(?:\s+-\S+)*\s+)?["']?\S*?fleet\.py["']?\s+(?P<verb>launch|relaunch|reset|rename|orchestrate|up|wake|fanout|retire|prune)\b(?P<rest>[^|&;]*)""")
RELEVANT = re.compile(r"\b(git|gh|fleet\.py)\b|sdlc\.check\.json|stack\.json")


def decide(decision: str, reason: str) -> None:
    """Gate prompts stay prompts in every mode: a human attached to a background session approves them there."""
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision, "permissionDecisionReason": reason}}))


def gate_open(cwd: str | None) -> bool:
    """True only in a repo never initialised (no .sdlc/) or when the tree and the check definition equal the last green check's."""
    root = st.root(cwd)
    if not (root / ".sdlc").exists():
        return True
    definition = st.definition(root)
    if isinstance(definition, str):
        raise RuntimeError(definition)  # noqa: TRY004 - an initialised repo without a usable definition is a closed gate
    state = st.load(cwd)
    return state.get("checked_hash") == st.tree_hash(cwd) and state.get("checked_definition") == st.fingerprint(definition)


def diagram_missing(cwd: str | None) -> bool:
    """With gates.diagram=require: a commit that touches source must also carry an updated docs/arch/ diagram (archdiff.py)."""
    if gates.current()["diagram"] != "require":
        return False
    changed = st.changed_paths(st.root(cwd))
    touches_code = any(p.rsplit(".", 1)[-1] in ("py", "ts", "tsx", "js", "jsx", "java", "scala", "kt", "go", "rs") for p in changed)
    return touches_code and not any(p.startswith("docs/arch/") for p in changed)


RECORD_TEMPLATE = """Commit message body must carry the design record:
  Assumptions:
  - <each assumption the change relies on, or: none>
  Design: docs/design/<branch>.md (entity, flow, state and API diagrams for what this change touches; updated in this commit)
  Pitfalls:
  - fixed: <hazard> at <file:line>
  - deferred: <hazard>, because <reason>   (or: none)"""
MESSAGE_FILE = re.compile(r"(?:-F|--file)[= ]\s*(\S+)")
SOURCE_EXT = ("py", "ts", "tsx", "js", "jsx", "java", "scala", "kt", "go", "rs")


def commit_message(command: str, cwd: str | None) -> str:
    """The message as the commit will see it: the command text (-m and heredocs) plus any -F file."""
    found = MESSAGE_FILE.search(command)
    if not found:
        return command
    path = Path(cwd or ".") / found.group(1).strip("'\"")
    return command + (path.read_text() if path.exists() else "")


def record_missing(command: str, cwd: str | None) -> list[str]:
    """Sections the commit message lacks; amending without a new message and a gate set to off are exempt."""
    if gates.current().get("record") == "off" or "--no-edit" in command:
        return []
    text = commit_message(command, cwd)
    missing = [s for s in ("Assumptions:", "Pitfalls:") if s not in text]
    changed = st.changed_paths(st.root(cwd))
    if any(p.rsplit(".", 1)[-1] in SOURCE_EXT for p in changed):
        if "Design:" not in text:
            missing.append("Design:")
        elif not any(p.startswith("docs/design/") for p in changed):
            missing.append("an updated docs/design/ file in this commit")
    return missing


def commit_blocked(command: str, cwd: str | None) -> bool:
    if not COMMIT.search(command) or gates.current()["commit"] == "off":
        return False
    missing = record_missing(command, cwd)
    if missing:
        print(f"sdlc: commit lacks {', '.join(missing)}.\n{RECORD_TEMPLATE}", file=sys.stderr)
        return True
    if diagram_missing(cwd):
        print("sdlc: this epic requires an architecture diagram of the diff in every commit. Run archdiff.py, git add docs/arch/, then commit.", file=sys.stderr)
        return True
    try:
        return not gate_open(cwd)
    except Exception as exc:  # fail closed: an unreadable repo must not let a commit through
        print(f"sdlc: commit gate could not run ({exc}); fix the repo or set SDLC_GATE=off", file=sys.stderr)
        return True


KEYS = "|".join(st.RECORDS)
STATE_FILE = r"(?:(?:\S*/)?\.sdlc/state\.json|(?<![\w./-])state\.json)"  # the record file, by its folder or bare inside it; not /tmp/state.json
RECORD_WRITE = re.compile(
    rf"state\.py\W+(?:(?:set|unset)\W+(?:{KEYS})\b|reviewed\b|mark-checked\b)"  # the CLI forms
    rf"|(?:>>?|\btee\b(?:\s+-a)?)\s*[\"']?{STATE_FILE}"  # a redirect or tee into the file
    rf"|\b(?:sed\s+-i|perl\s+-pi)\b[^|;&]*{STATE_FILE}|\b(?:cp|mv|install|ln)\b[^|;&]*(?:{STATE_FILE}|\.sdlc/?)[\"']?\s*(?:[;&|]|$)"  # an in-place edit, or the file or its folder as destination
)
CODE_FORGE = re.compile(rf"\b(?:mark_checked|record_review)\b|\bimport\s+state\b|\bfrom\s+state\b|\b(?:{KEYS})\b|checked_")  # judged on the code body only
WRITE_SIGN = re.compile(r"open\([^)]*,\s*[\"'][wa]|\.write|\bdump\b|write_text|os\.(?:replace|rename)|shutil\.")
HEREDOC_BODY = re.compile(r"(?:\$\(\s*cat\s*)?<<-?\s*[\"']?(\w+)[\"']?[^\n]*\n.*?\n\1\b[^\n]*", re.S)
READING_HOOK = re.compile(r"\s*(?:cd\s+\S+\s*&&\s*)?(?:cat|less|head|tail|grep|wc|ls|git\s+(?:add|diff|show|log|status|blame|commit))\b[^;&<>$`|]*(?:\|\s*(?:head|tail|wc|sort|grep)\b[^;&<>$`|]*)*$")  # no rg (--pre) and no sed (e command): either can run a program
SEGMENT_END = re.compile(r"\s*(?:&&|;|\|\|)\s*")
QUIET = re.compile(r"\s*(?:\d?>\s*/dev/null|2>&1)")


def only_reads_the_hook(command: str) -> bool:
    """Every command in the line is a plain read or a commit, so naming reviewrec.py cannot run it."""
    stripped = QUIET.sub("", HEREDOC_BODY.sub("", command)).strip()
    return all(READING_HOOK.match(part) or re.fullmatch(r"cd\s+\S+", part.strip()) for part in SEGMENT_END.split(stripped) if part.strip())


CODE_WRITE = re.compile(rf"(?:python[\d.]*|node|ruby|perl)\b.*?(?:\s-[ce]\b|<<)")


def forges_record(command: str) -> bool:
    """check.py records a green tree and the reviewer hook records a review; a command shaped like a write of either record is a forgery attempt.
    Reading state.json, or naming a key in other work (grep, a commit message, a test filter), is not."""
    code = CODE_WRITE.search(command)
    body = command[code.end():] if code else ""
    runs_hook = "reviewrec.py" in command and not only_reads_the_hook(command)  # the hook runs it, never a command: its payload is whatever stdin says
    return runs_hook or bool(RECORD_WRITE.search(command)) or bool(code and (CODE_FORGE.search(body) or (re.search(r"state[\"']?\s*\+|\.sdlc\b.*\bstate|state\.json", body) and WRITE_SIGN.search(body))))


DEFINITION_PATH = r"""(?:[^\s;&|<>"']*/)?(?:sdlc\.check\.json|\.sdlc/stack\.json)"""
BARE_STACK = r"(?<![\w./-])stack\.json"  # the same file, named from inside .sdlc/


def shell_writes(name: str) -> str:
    """The shell forms that change the file: a redirect or tee into it, an edit, removal or move of it, or a copy onto it."""
    target = rf"""["']?(?:{name})(?![\w.-])["']?"""
    return (rf"(?:>>?\|?|\btee\b(?:\s+-a)?)\s*{target}"
            rf"|\b(?:rm|mv|truncate|sed\s+-i|perl\s+-p?i)\b[^;&|\n]*?{target}"
            rf"|\b(?:cp|install|ln)\b[^;&|\n]*\s{target}\s*(?:[;&|\n]|$)"
            rf"|\bgit\b[^;&|\n]*?\s(?:checkout|restore)\b[^;&|\n]*?{target}"
            rf"|\bof={target}")


SHELL_BODY = re.compile(r"""(?:\b(?:ba|z|da)?sh(?:\s+-\w+)*\s+-\w*c|\beval)\s+(["'])(.*?)\1""", re.DOTALL)  # a quoted string a shell will run


def writes_definition(command: str) -> bool:
    """A shell command or interpreter body that changes what the check gate runs. Heredoc data and quoted prose are not commands."""
    shown = isolate.without_heredoc_bodies(command)
    names = [DEFINITION_PATH] + ([BARE_STACK] if ".sdlc" in shown else [])
    unquoted = isolate.QUOTED.sub(lambda m: "''" if " " in m.group(0) else m.group(0), shown)
    unquoted = "\n".join([unquoted] + [body for _, body in SHELL_BODY.findall(shown)])
    code = CODE_WRITE.search(shown)
    body = shown[code.end():] if code else ""
    return any(re.search(shell_writes(n), unquoted) or bool(re.search(n, body) and WRITE_SIGN.search(body)) for n in names)


def review_missing(command: str, cwd: str | None) -> bool:
    """With gates.review=require: a PR is opened only for the HEAD the last /sdlc:review recorded (written only by reviewrec.py on SubagentStop)."""
    pr = PR_ACTION.search(command)
    if not pr or pr.group("verb") == "merge" or gates.current()["review"] != "require":
        return False
    if OTHER_HEAD.search(command[pr.end():]) or MOVES_HEAD.search(command):
        return True  # another branch, another repo, or a HEAD that moves before gh runs: the record cannot vouch for it
    state, head = st.load(cwd), st.head_sha(cwd)
    reviewed = state.get("reviewed_head")
    return not reviewed or not head or reviewed != head or state.get("reviewed_tree") != st.tree_hash(cwd)


def behind_base(command: str, cwd: str | None) -> bool:
    """A fleet agent's gh pr merge needs a branch that contains the base tip and a check run against that tip (rebase, then /sdlc:check).
    An unknown base is not reported, so a repo without a recorded base is never blocked."""
    pr = PR_ACTION.search(command)
    if not pr or pr.group("verb") != "merge" or not os.environ.get("SDLC_AGENT_NAME") or os.environ["SDLC_AGENT_NAME"] == "orchestrator":
        return False
    state = st.load(cwd)
    tip = st.base_tip(state, cwd)
    if not tip:
        return False
    contains = subprocess.run(["git", "merge-base", "--is-ancestor", tip, "HEAD"], cwd=st.root(cwd), capture_output=True).returncode == 0
    return not contains or state.get("checked_base") != tip


def fleet_gate(command: str) -> str | None:
    """The gate an orchestrator's fleet.py command acts under; a dry run (no --run) acts on nothing."""
    found = FLEET.search(command)
    if not found or "--run" not in found.group("rest").split():
        return None
    verb, rest = found.group("verb"), found.group("rest").split()
    if verb == "retire":
        return "clone_delete" if "--delete-clone" in rest else "retire"
    return {"prune": "cleanup", "wake": "wake", "fanout": "wake"}.get(verb, "launch")


def confirmations(command: str) -> None:
    """Human gates per SDLC_GATES; the bare force-push denial never relaxes."""
    gate = gates.current()
    acting = fleet_gate(command)
    if acting and gate[acting] == "ask":
        return decide("ask", f"sdlc: confirm fleet action ({acting} gate)")
    push = PUSH.search(command)
    rest = re.sub(r"(^|\s)--force-with-lease(=\S*)?(?=\s|$)", " ", push.group("rest")) if push else ""
    if push and FORCE.search(rest):
        decide("deny", "sdlc: bare force-push denied; use --force-with-lease")
    elif push and REMOTE_DELETE.search(push.group("rest")) and gate["branch_delete"] == "ask":
        decide("ask", "sdlc: confirm remote branch delete")
    elif push and gate["push"] == "ask":
        decide("ask", "sdlc: confirm push")
    elif (pr := PR_ACTION.search(command)) and gate["merge" if pr.group("verb") == "merge" else "pr"] == "ask":
        decide("ask", "sdlc: confirm PR merge" if pr.group("verb") == "merge" else "sdlc: confirm PR action (gh may push the branch first)")
    elif BRANCH_DELETE.search(command) and gate["branch_delete"] == "ask":
        decide("ask", "sdlc: confirm branch delete")


def _main() -> int:
    event = json.load(sys.stdin)
    command = event.get("tool_input", {}).get("command", "")
    if os.environ.get("SDLC_GATE") == "off" or not (RELEVANT.search(command) or forges_record(command)):
        return 0
    if commit_blocked(command, event.get("cwd")):
        print("sdlc: tree changed since the last green check (or the check definition did). Run /sdlc:check, then commit.", file=sys.stderr)
        if not re.match(r"\s*git\b[^;&|]*\bcommit\b", command):  # the hook denies the whole call before any part of it runs
            print("sdlc: nothing in this command ran, including any git add before the commit; run the git add on its own, then check, then commit.", file=sys.stderr)
        return 2
    if forges_record(command):
        decide("deny", "sdlc: the check and review records are written only by check.py and the reviewer agent's result; run /sdlc:check or /sdlc:review instead of writing them")
        return 0
    if os.environ.get("SDLC_AGENT_NAME") and writes_definition(command):
        decide("deny", "sdlc: sdlc.check.json and .sdlc/stack.json define the check and agents do not write them: a change goes through a PR a human merges (stack.json: /sdlc:init writes it)")
        return 0
    if review_missing(command, event.get("cwd")):
        decide("deny", "sdlc: this epic requires a review of the current HEAD before a PR (run gh pr create on its own, from the reviewed branch); HEAD moved or was never reviewed: run /sdlc:review over the new commits, then open the PR")
        return 0
    if behind_base(command, event.get("cwd")):
        decide("deny", "sdlc: the base moved past your branch or your last check: /sdlc:rebase, /sdlc:check, then merge")
        return 0
    confirmations(command)
    return 0


def main() -> int:
    try:
        return _main()
    except Exception as exc:  # a crash must block, not rely on the host's onFailure
        print(f"sdlc: guard could not run ({exc}); set SDLC_GATE=off to bypass", file=sys.stderr)
        return 2


if __name__ == "__main__":
    import hooktime

    sys.exit(hooktime.timed("guard", main))
