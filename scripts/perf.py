#!/usr/bin/env python3
"""The measured side of delivered experience: the stack's perf command and the budgets it is held to."""
from __future__ import annotations

import contextlib
import json
import math
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import frontend
import state as st

LIGHTHOUSE = {"largest-contentful-paint": "lcp_ms", "cumulative-layout-shift": "cls", "total-blocking-time": "tbt_ms"}
USAGE = "usage: perf.py measure base|head [--dir <checkout>] [-- <command>] | delta | impact"
TIMEOUT_S = 300
RESPONSIVENESS = {"tbt_ms": 200, "inp_ms": 200}  # lab runs report the first, field data the second
BINARY = re.compile(r"\.(png|jpe?g|gif|webp|avif|ico|woff2?|ttf|otf)$", re.I)
SEO_TAGS = {
    "title": r"<title\b", "description": r"name=.description\b", "canonical": r"\bcanonical\b", "hreflang": r"\bhreflang\b",
    "h1": r"<h1\b", "structured data": r"application/ld\+json", "robots": r"noindex|nofollow|name=.robots\b",
    "social cards": r"og:|twitter:", "page metadata": r"\b(generateMetadata|export const metadata)\b",
}


def is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def objects(text: str) -> list[dict]:
    """Every JSON object that starts a line, whether it fits on that line or is a pretty-printed report."""
    decoder, found, end = json.JSONDecoder(), [], 0
    for start in (m.start() for m in re.finditer(r"^\{", text, re.M)):
        if start >= end:
            try:
                value, end = decoder.raw_decode(text, start)
            except ValueError:
                continue
            found.append(value)
    return found


def from_lighthouse(report: dict) -> dict:
    audits = report["audits"]
    values = {name: audits.get(audit, {}).get("numericValue") for audit, name in LIGHTHOUSE.items()}
    route = urlsplit(str(report.get("requestedUrl", ""))).path or "/"
    return {"route": route, **{k: round(v, 3 if k == "cls" else 0) for k, v in values.items() if is_number(v)}}


def metrics(text: str) -> list[dict]:
    """Rows such as {"route": "/", "lcp_ms": 1800, "cls": 0.02}; a Lighthouse JSON report becomes one row."""
    return [from_lighthouse(o) if isinstance(o.get("audits"), dict) else o for o in objects(text)]


def applicable(budgets: dict, rows: list[dict]) -> tuple[dict, list[str]]:
    """The ceilings this run is held to. Budgeting either responsiveness metric budgets whichever one the run reports,
    at its default when stack.json names only the other."""
    if not RESPONSIVENESS.keys() & budgets.keys():
        return budgets, []
    reported = {name: budgets.get(name, default) for name, default in RESPONSIVENESS.items() if any(name in r for r in rows)}
    others = {name: limit for name, limit in budgets.items() if name not in RESPONSIVENESS}
    missing = [] if reported else ["responsiveness not reported: print tbt_ms (lab) or inp_ms (field), or remove the budget"]
    return {**others, **reported}, missing


def budget_failures(budgets: object, rows: list[dict]) -> list[str]:
    """Why the budgets are not met. A budget nobody measured is a failure, never a pass."""
    if not isinstance(budgets, dict) or not all(is_number(v) for v in budgets.values()):
        return ["budgets in stack.json must be an object of metric: number"]
    limits, failures = applicable(budgets, rows)
    for name, limit in limits.items():
        reported = [row[name] for row in rows if name in row]
        if not reported:
            failures.append(f"{name} not reported: print it as a JSON line, or remove the budget")
        elif not all(is_number(v) for v in reported):
            failures.append(f"{name} reported as something other than a number")
        elif max(reported) > limit:
            failures.append(f"{name} {max(reported)} over budget {limit}")
    return failures


def keep_output(root, step: str, text: str) -> None:
    """A step's whole output in .sdlc/check/<step>.log, outside the recorded tree; prints where. Never changes a verdict."""
    target = Path(root) / ".sdlc" / "check" / f"{step.replace('/', '-')}.log"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        st.exclude_from_git(Path(root))
        target.write_text(text, encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return
    print(f"full output: {target}")


def terminated(signum, frame) -> None:
    sys.exit(128 + signum)


def kill_group(process: subprocess.Popen) -> None:
    """Also after a normal exit: a server the command left in the background would hold its port into the next run."""
    with contextlib.suppress(ProcessLookupError, PermissionError):  # macOS says EPERM for a group of zombies
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def bounded(command: str, cwd, timeout: object, partial: list | None = None, key: str = "perf_timeout_s", started=None) -> tuple[subprocess.CompletedProcess | None, str]:
    """The finished command, or None and why it has no result. Output goes to files, so a child left holding it cannot
    hang the caller; the command leads its own process group, which is killed once it is over, however it ended.
    `partial` gets what a command over its timeout had written; `key` is the setting the message names; `started` is told the group's id."""
    if not is_number(timeout) or timeout <= 0:
        return None, f"{key} must be a positive number of seconds"
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        # a hangup too: the step has its own session, so a closed terminal reaches only this process (nohup's ignore stays)
        caught = [s for s in (signal.SIGTERM, signal.SIGHUP) if s == signal.SIGTERM or signal.getsignal(s) != signal.SIG_IGN]
        process, why = None, ""
        noted: list[int] = []

        def stop(signum, frame) -> None:
            if process is None:  # Popen is still returning: exiting now would leave a step nobody ends
                noted.append(signum)
            else:
                terminated(signum, frame)

        previous = {s: signal.signal(s, stop) for s in caught}
        try:
            process = subprocess.Popen(command, shell=True, cwd=cwd, stdout=out, stderr=err, start_new_session=True)
            if noted:
                terminated(noted[0], None)
            if started:
                started(process.pid)
            process.wait(timeout)
        except subprocess.TimeoutExpired:
            why = f"timed out after {timeout:g}s ({key})"
        finally:
            if process:
                kill_group(process)
            for number, handler in previous.items():
                signal.signal(number, handler)
            if noted and process is None:  # Popen failed: the signal still ends the check
                terminated(noted[0], None)
        texts = [(f.seek(0), f.read().decode(errors="replace"))[1] for f in (out, err)]
    if why:
        if partial is not None:
            partial.extend(texts)
        return None, why
    return subprocess.CompletedProcess(command, process.returncode, *texts), ""


def gate(stack: dict, root, started=None, ran: dict | None = None) -> bool:
    """True when perf passes or does not apply. It applies when front-end files differ from the base, or the base is unknown.
    A command that did run puts its verdict in `ran["perf"]`."""
    if frontend.changed(root, st.load(str(root)).get("base_sha")) == []:
        return True
    command = stack.get("commands", {}).get("perf")
    if not command:
        print("SKIP perf: front-end files changed and stack.json has no perf command")
        return True
    partial: list = []
    if ran is not None:
        ran["perf"] = "fail"  # what the row says if the command is interrupted
    out, why = bounded(command, root, stack.get("perf_timeout_s", TIMEOUT_S), partial, started=started)
    if out is None:
        print(f"FAIL perf: {command}\n{why}")
        keep_output(root, "perf", "".join(partial))
        return False
    failures = [f"exit {out.returncode}"] if out.returncode else budget_failures(stack.get("budgets", {}), metrics(out.stdout))
    if ran is not None:
        ran["perf"] = "fail" if failures else "pass"
    print(f"{'FAIL' if failures else 'PASS'} perf: {command}")
    if failures:
        print("\n".join((out.stdout + out.stderr).strip().splitlines()[-12:] + failures))
        keep_output(root, "perf", out.stdout + out.stderr)
    return not failures


def stored(root: Path, label: str) -> Path:
    return root / ".sdlc" / "perf" / f"{label}.json"


def stamp(label: str, where: Path) -> list:
    """What the numbers describe: head is the exact tree they were taken from, base is a commit."""
    sha = st.head_sha(str(where))
    return [sha, st.tree_hash(str(where))] if label == "head" else [sha]


def measure(root: Path, label: str, where: Path, command: str, timeout: object) -> int:
    target = stored(root, label)
    target.unlink(missing_ok=True)
    out, why = bounded(command, where, timeout)
    if out is None:
        print(f"not measured ({label}): {why}")
        return 1
    rows = metrics(out.stdout)
    if out.returncode or not rows:
        print(f"not measured ({label}): exit {out.returncode}, {len(rows)} metric row(s)")
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"stamp": stamp(label, where), "rows": rows}))
    print(f"measured {label}: {len(rows)} row(s)")
    return 0


def numbers(root: Path, label: str, expected: list) -> dict:
    """{(route, metric): value} from a measurement that still describes `expected`; empty when stale or absent."""
    try:
        saved = json.loads(stored(root, label).read_text())
    except (OSError, ValueError):
        return {}
    if saved.get("stamp") != expected:
        return {}
    values = [((str(r.get("route", "/")), k), v) for r in saved["rows"] for k, v in r.items() if is_number(v)]
    return dict(sorted(values))  # the last of each key wins, which is its worst value, as the budgets judge it


def deltas(root: Path) -> list[str]:
    head = numbers(root, "head", stamp("head", root))
    base = numbers(root, "base", [st.load(str(root)).get("base_sha")])
    lines = []
    for (route, name), value in sorted(head.items()):
        before = base.get((route, name))
        change = f"{value:g} (no base)" if before is None else f"{before:g} -> {value:g} ({round(value - before, 3):+g})"
        lines.append(f"{route} {name} {change}")
    return lines


def changed_lines(root: Path, base: str, files: list[str]) -> str:
    """Added and removed lines of those files against the base; an untracked file counts whole."""
    diff = st.git(root, "diff", "--unified=0", "--no-color", base, "--", *files).splitlines()
    lines = [line[1:] for line in diff if line[:1] in "+-" and not line.startswith(("+++", "---"))]
    untracked = set(st.git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", *files).split("\0")) - {""}
    readable = [root / name for name in sorted(untracked) if not BINARY.search(name)]
    return "\n".join(lines + [f.read_text(errors="ignore") for f in readable if f.is_file() and not f.is_symlink()])


def seo_changes(root: Path, base: str, files: list[str]) -> list[str]:
    text = changed_lines(root, base, files)
    tags = [name for name, pattern in SEO_TAGS.items() if re.search(pattern, text, re.I)]
    return sorted(tags + [Path(f).name for f in files if re.search(r"(robots\.txt|sitemap[^/]*)$", Path(f).name)])


def impact(root: Path) -> str:
    """The one line wrap and the PR body carry."""
    base = st.load(str(root)).get("base_sha")
    files = frontend.changed(root, base)
    if files == []:
        return "User-visible impact: none (no front-end files changed)"
    if files is None:
        return "User-visible impact: unknown (no comparable base; run /sdlc:init)"
    measured = "; ".join(deltas(root)[:8]) or "not measured"
    return f"User-visible impact: CWV and bundle: {measured} | SEO tags changed: {', '.join(seo_changes(root, base, files)) or 'none'}"


def stack_config(root: Path) -> dict:
    """The check definition, or empty when unusable: an explicit command is still measured, under the default timeout."""
    config = st.definition(root)
    return config if isinstance(config, dict) else {}


def parse_measure(root: Path, argv: list[str]) -> tuple[str, Path, str, object] | None:
    head, words = (argv[:argv.index("--")], argv[argv.index("--") + 1:]) if "--" in argv else (argv, [])
    command = words[0] if len(words) == 1 else shlex.join(words)  # one word is a whole shell command
    if not head or head[0] not in ("base", "head") or len(head) not in (1, 3) or (len(head) == 3 and head[1] != "--dir"):
        return None
    config = stack_config(root)
    command = command or (config.get("commands") or {}).get("perf")
    where = Path(head[2]) if len(head) == 3 else root
    return (head[0], where, command, config.get("perf_timeout_s", TIMEOUT_S)) if command else None


def main(argv: list[str]) -> int:
    root = st.root()
    if argv == ["delta"]:
        print("\n".join(deltas(root)) or "not measured: run perf.py measure head on this tree")
        return 0
    if argv == ["impact"]:
        print(impact(root))
        return 0
    parsed = parse_measure(root, argv[1:]) if argv[:1] == ["measure"] else None
    if not parsed:
        print(USAGE, file=sys.stderr)
        return 2
    return measure(root, *parsed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
