"""Questions that wait for the owner, in one place: `fleet.py ask` and `fleet.py answer` over one record. A question has a
number that is never given twice. An answer picks one of its letters and nothing else: it opens no gate, grants no trust
and allows no refused command. Python 3.9+."""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import sys
import tempfile
from collections.abc import Generator
from pathlib import Path

import bus
from fleet_core import _load, load_fleet, sessions_file

MARKUP = re.compile(r"[`*<>\[\]()|]")
LINK = re.compile(r"\S*(?:\w:/+|www\.)\S*", re.IGNORECASE)  # applied after MARKUP, which could otherwise piece one together
REPLY = re.compile(r"(\d+)\s*([a-d])", re.IGNORECASE)
LETTERS = "abcd"
KEPT = dt.timedelta(days=30)  # how long an answered question stays in the record
SHOWN = dt.timedelta(hours=24)  # how long the page shows an answer, so the owner can object
TERMINAL = "terminal"
NOTHING_ELSE = "A reply picks an answer only: it opens no gate, grants no trust and allows no refused command."


class Damaged(Exception):
    """The record does not read; it is left as it is."""


def clean(text: str, longest: int) -> str:
    """Words a session wrote, as they may be shown to the owner: one line, no markup, no link."""
    plain = LINK.sub("", MARKUP.sub("", "".join(c if c.isprintable() else " " for c in text)))
    return " ".join(plain.split())[:longest].rstrip()


def now() -> dt.datetime:
    return dt.datetime.now().astimezone()  # aware, and 3.9 has no datetime.UTC


def record_file(root: Path) -> Path:
    return root / bus.ORCHESTRATOR / "decisions.json"


def read(root: Path) -> dict:
    path = record_file(root)
    if not path.exists():
        return {"next": 1, "questions": []}
    try:
        found = json.loads(path.read_text())
        for q in found["questions"]:
            _ = q["n"], q["by"], q["question"], q["options"][q["recommended"]], q["meanwhile"], q["unanswered"]
            dt.datetime.fromisoformat((q["answer"] or q)["at"])
        if not isinstance(found["next"], int):
            raise TypeError("next")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Damaged(f"{path} does not read ({type(error).__name__}); it is kept as it is, mend or move it") from error
    return found


@contextlib.contextmanager
def locked(root: Path) -> Generator[dict, None, None]:
    """The record, read and written back under one lock; a change that raises writes nothing."""
    path = record_file(root)
    path.parent.mkdir(exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        record = read(root)
        yield record
        oldest = now() - KEPT
        record["questions"] = [q for q in record["questions"] if not q["answer"] or dt.datetime.fromisoformat(q["answer"]["at"]) > oldest]
        handle, staged = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                out.write(json.dumps(record, indent=1) + "\n")
            os.replace(staged, path)
        finally:
            Path(staged).unlink(missing_ok=True)


def speaker(root: Path) -> str:
    """Who is typing: an agent's name, "orchestrator", "session" for one outside the fleet, or "terminal". Any sign of an
    agent makes it that agent: its environment, the folder it works in, or its recorded session id."""
    fleet = load_fleet(root)
    names = [a["name"] for a in fleet["agents"]]
    workspace = os.environ.get("SDLC_AGENT_WORKSPACE")
    here, session = Path.cwd().resolve(), os.environ.get("CLAUDE_CODE_SESSION_ID")
    recorded = _load(sessions_file(root), {})
    signs = [os.environ.get("SDLC_AGENT_NAME"), Path(workspace).name if workspace else None,
             *(n for n in names if (root / n).resolve() in (here, *here.parents)),
             *(n for n, sid in recorded.items() if session and sid == session)]
    if agent := next((s for s in signs if s and s != bus.ORCHESTRATOR), None):
        return agent
    if any(signs) or os.environ.get("SDLC_FLEET_ROOT"):
        return bus.ORCHESTRATOR
    return "session" if os.environ.get("CLAUDECODE") else TERMINAL


def add(root: Path, by: str, question: str, options: dict, recommended: str, meanwhile: str, unanswered: str) -> int:
    with locked(root) as record:
        number = max([record["next"], *(q["n"] + 1 for q in record["questions"])])
        record["next"] = number + 1
        record["questions"].append({"n": number, "by": by, "at": now().isoformat(), "question": question, "options": options,
                                    "recommended": recommended, "meanwhile": meanwhile, "unanswered": unanswered, "answer": None})
    return number


def give(root: Path, line: str, by: str, said: str) -> tuple[list[dict], list[str]]:
    """Answer every part of "1 a, 3 b", or none: the problems are returned and the record stays as it was."""
    picked, problems = {}, []
    for part in filter(None, (p.strip() for p in re.split(r"[,;]", line))):
        found = REPLY.fullmatch(part)
        if not found:
            problems.append(f"{part!r} is not a number and a letter")
        elif int(found.group(1)) in picked:
            problems.append(f"question {int(found.group(1))} is named twice")
        else:
            picked[int(found.group(1))] = found.group(2).lower()
    if not picked and not problems:
        problems.append("no answer given")
    done = []
    with contextlib.suppress(LookupError), locked(root) as record:
        known = {q["n"]: q for q in record["questions"]}
        for number, letter in picked.items():
            q = known.get(number)
            if not q:
                problems.append(f"there is no question {number}")
            elif q["answer"]:
                problems.append(f"question {number} is answered already ({q['answer']['letter']})")
            elif letter not in q["options"]:
                problems.append(f"question {number} has no answer {letter}; it has {', '.join(q['options'])}")
            else:
                q["answer"] = {"letter": letter, "by": by, "at": now().isoformat(), **({"said": said} if said else {})}
                done.append(q)
        if problems:
            raise LookupError  # leaves the lock without writing
    return ([] if problems else done), problems


def how(answer: dict) -> str:
    if answer["by"] == TERMINAL:
        return "from a terminal"
    who = "the orchestrator" if answer["by"] == bus.ORCHESTRATOR else "a session outside the fleet"
    return f"passed on by {who}, typed: \"{clean(answer.get('said', ''), 100)}\""


def open_questions(root: Path) -> list[dict]:
    return [q for q in read(root)["questions"] if not q["answer"]]


def shown(q: dict) -> str:
    """An open question as the page says it, one short line each, so a phone shows it."""
    options = [f"  {k}) {clean(v, 80)}{' (recommended)' if k == q['recommended'] else ''}" for k, v in q["options"].items()]
    return "\n".join([f"#{int(q['n'])} {clean(q['by'], 40)} asks: {clean(q['question'], 200)}", *options,
                      f"  meanwhile: {clean(q['meanwhile'], 120)}", f"  if nobody answers: {clean(q['unanswered'], 120)}"])


def recent_answers(root: Path) -> list[str]:
    since = now() - SHOWN
    found = [q for q in read(root)["questions"] if q["answer"] and dt.datetime.fromisoformat(q["answer"]["at"]) > since]
    return [f"- answered #{int(q['n'])} {q['answer']['letter']}) {clean(q['options'][q['answer']['letter']], 60)} · {how(q['answer'])}" for q in found]


def tell(root: Path, sender: str, to: str, text: str, *, wake: bool) -> None:
    bus.send((root, sender), to, text, quiet=not wake)
    if wake:
        os.environ.setdefault("SDLC_FLEET_ROOT", str(root))  # a terminal has none, and the wake needs it
        bus.wake_recipient(to)


def refresh(root: Path) -> None:
    try:
        import fleet_status

        fleet_status.write(root)
    except Exception as error:  # noqa: BLE001 - the record is written; the watcher writes the page again
        print(f"sdlc: the status page was not updated ({type(error).__name__})", file=sys.stderr)


def ask_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fleet.py ask", allow_abbrev=False)
    parser.add_argument("question", help="one sentence")
    for letter in LETTERS:
        parser.add_argument(f"--{letter}", metavar="ANSWER", required=letter in "ab")
    parser.add_argument("--recommend", required=True, choices=list(LETTERS))
    parser.add_argument("--meanwhile", required=True, help="what you do until it is answered")
    parser.add_argument("--unanswered", required=True, help="what happens if nobody answers")
    return parser


def ask(root: Path, args: list[str]) -> int:
    me = speaker(root)
    if me != bus.ORCHESTRATOR and me not in [a["name"] for a in load_fleet(root)["agents"]]:
        print("fleet.py ask is for the fleet's agents and its orchestrator", file=sys.stderr)
        return 2
    try:
        said = ask_parser().parse_args(args)
    except SystemExit as stop:
        return int(stop.code or 0)
    options = {k: getattr(said, k) for k in LETTERS if getattr(said, k) is not None}
    texts = {"question": (said.question, 200), "meanwhile": (said.meanwhile, 120), "unanswered": (said.unanswered, 120),
             **{f"--{k}": (v, 80) for k, v in options.items()}}
    wrong = [f"{name} must be 1 to {most} characters" for name, (text, most) in texts.items() if not 0 < len(text.strip()) <= most]
    if list(options) != list(LETTERS[:len(options)]) or said.recommend not in options:
        wrong.append("give the answers in order from --a, and recommend one of them")
    if wrong:
        print("\n".join(wrong), file=sys.stderr)
        return 2
    number = add(root, me, said.question.strip(), options, said.recommend, said.meanwhile.strip(), said.unanswered.strip())
    if me != bus.ORCHESTRATOR:
        tell(root, me, bus.ORCHESTRATOR, f"question {number} for the owner: {clean(said.question, 200)} (recommended {said.recommend}); "
                                         "it is on the status page", wake=False)
    refresh(root)
    print(f"question {number} asked; recommended {said.recommend}. {NOTHING_ELSE}")
    return 0


def answer(root: Path, args: list[str]) -> int:
    me = speaker(root)
    if me not in (TERMINAL, "session", bus.ORCHESTRATOR):
        print("an agent does not answer a question, its own or another's: the owner does", file=sys.stderr)
        return 2
    words, said = list(args), ""
    if "--said" in words:
        at = words.index("--said")
        said, words = " ".join(words[at + 1:]).strip(), words[:at]
    if me != TERMINAL and not said:
        print("in a session, pass the owner's own words: fleet.py answer \"1 a\" --said \"<what they typed>\"", file=sys.stderr)
        return 2
    done, problems = give(root, " ".join(words), me, said)
    if problems:
        print("nothing changed: " + "; ".join(problems), file=sys.stderr)
        return 2
    sender = "owner" if me == TERMINAL else bus.ORCHESTRATOR
    for q in done:
        letter = q["answer"]["letter"]
        text = f"answer to your question {q['n']} ({clean(q['question'], 200)}): {letter}) {clean(q['options'][letter], 80)}, {how(q['answer'])}. {NOTHING_ELSE}"
        if q["by"] != me:
            tell(root, sender, q["by"], text, wake=True)
        print(f"question {q['n']}: {letter}) {q['options'][letter]} (asked by {q['by']})")
    refresh(root)
    return 0


def command(root: Path, verb: str, args: list[str]) -> int:
    try:
        return (ask if verb == "ask" else answer)(root, args)
    except Damaged as damaged:
        print(f"nothing changed: {damaged}", file=sys.stderr)
        return 2
