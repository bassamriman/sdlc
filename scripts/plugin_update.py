"""`fleet.py plugin`: the installed commit, what waits, and which code each session works with. Reading asks nobody and
fetches nothing. Python 3.9+."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import signal
import subprocess
import tempfile
import time
from collections.abc import Generator
from pathlib import Path

import record
from fleet_file import AGENT_NAME

PLUGIN = Path(__file__).resolve().parent.parent
SHOWN, TITLE = 15, 100
LOADS = ("startup", "resume")  # the sources that start a process, which is when skills, agents and the hook list are read
MERGE = re.compile(r"Merge pull request #(\d+) ")
SQUASH = re.compile(r"(.*) \(#(\d+)\)$")
CHANGES = ("An update changes the hooks and scripts of every session at once; skills, agents and the list of hooks change "
           "for a session only when it next starts.")


def git(root: Path, *args: str, timeout: int = 30) -> str | None:
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def is_checkout(root: Path) -> bool:
    """The plugin folder is a checkout of its own, not a folder inside some other repository."""
    return git(root, "rev-parse", "--show-toplevel") in (str(root), str(root.resolve()))


def upstream(root: Path) -> str | None:
    """The origin's default branch, the only one an update follows; None when the checkout does not know it."""
    return git(root, "symbolic-ref", "-q", "refs/remotes/origin/HEAD")


def short(root: Path, ref: str) -> str | None:
    return git(root, "rev-parse", "--short=12", ref)


def fetched(root: Path) -> str:
    common = git(root, "rev-parse", "--git-common-dir")
    try:
        at = (root / str(common) / "FETCH_HEAD").stat().st_mtime
    except OSError:
        return "never fetched since it was cloned"
    minutes = int((time.time() - at) // 60)
    age = f"{minutes} minutes" if minutes < 120 else f"{minutes // 60} hours" if minutes < 2880 else f"{minutes // 1440} days"
    return f"last fetch {age} ago"


def arrived(root: Path, span: str) -> tuple[list[str], int]:
    """(one line per merged pull request on the first parents of `span`, newest first; the number of other commits)."""
    log = git(root, "log", "--first-parent", "-z", "--format=%s%n%b", span) or ""
    titles, others = [], 0
    for entry in filter(None, log.split("\0")):
        subject, _, body = entry.partition("\n")
        if merge := MERGE.match(subject):
            titles.append(f"#{merge.group(1)} {next(filter(None, body.splitlines()), subject)}")
        elif squash := SQUASH.match(subject):
            titles.append(f"#{squash.group(2)} {squash.group(1)}")
        else:
            others += 1
    return titles, others


def plain(title: str) -> str:
    """Somebody else wrote it: printable characters only, and not too many."""
    kept = "".join(c for c in title if c.isprintable())
    return kept if len(kept) <= TITLE else kept[:TITLE - 1] + "…"


def counted(number: int, word: str) -> str:
    return f"{number} {word}{'' if number == 1 else 's'}"


def waiting_lines(titles: list[str], others: int) -> list[str]:
    lines = [f"{counted(len(titles), 'merged pull request')} waiting" + (":" if titles else "")]
    lines += [f"  {plain(t)}" for t in titles[:SHOWN]]
    if len(titles) > SHOWN:
        lines.append(f"  and {len(titles) - SHOWN} more")
    if others:
        lines.append(f"and {counted(others, 'other commit')} outside a pull request")
    return lines


def describe_code(root: Path) -> list[str]:
    if not is_checkout(root):
        return [f"Plugin folder {root} is no git checkout (an installed copy): update it with Claude Code's /plugin."]
    head = f"Installed: {short(root, 'HEAD')} of {git(root, 'log', '-1', '--format=%cs')}, in {root}"
    target = upstream(root)
    if target is None:
        return [head, "The origin's default branch is unknown here: git remote set-head origin --auto sets it."]
    titles, others = arrived(root, f"HEAD..{target}")
    return [head, *waiting_lines(titles, others), f"(from local refs, {fetched(root)})"]


def record_file(fleet_root: Path, name: str) -> Path:
    return fleet_root / "orchestrator" / "loaded" / f"{name}.json"


def record_loaded(plugin: Path, event: dict) -> None:
    """Called by the session start hook: what this fleet session loaded. Git's files are read, no git is started."""
    root, name = os.environ.get("SDLC_FLEET_ROOT"), os.environ.get("SDLC_AGENT_NAME", "")
    if not root or not AGENT_NAME.fullmatch(name) or event.get("source") not in LOADS:
        return
    target = record_file(Path(root), name)
    target.parent.mkdir(parents=True, exist_ok=True)
    found = {"session": event.get("session_id"), "commit": record.commit_of(plugin)}
    partial = target.with_suffix(f".{os.getpid()}.tmp")
    partial.write_text(json.dumps(found) + "\n")
    os.replace(partial, target)


def loaded(fleet_root: Path, name: str, session: str | None) -> str | None:
    """The commit that this very session loaded; None when nothing says so."""
    if not AGENT_NAME.fullmatch(name):
        return None
    try:
        found = json.loads(record_file(fleet_root, name).read_text())
        return found["commit"] if found["session"] == session else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def live_fleets(rows: list) -> dict[tuple[Path, str], list[tuple[str, str | None]]]:
    """(fleet root, epic) -> (agent, session id) of every live session that belongs to a fleet."""
    found: dict = {}
    for row in rows:
        parts, folder = str(row.get("name") or "").split("/"), Path(str(row.get("cwd") or os.sep))
        if not row.get("pid") or len(parts) != 3 or parts[0] != "sdlc":
            continue
        root = next((p for p in (folder, *folder.parents) if (p / ".sdlc" / "fleet.json").exists()), None)
        if root:
            found.setdefault((root.resolve(), parts[1]), []).append((parts[2], row.get("sessionId")))
    return found


def session_line(installed: str | None, name: str, commit: str | None) -> str:
    said = "unknown (started before this was recorded)" if commit is None else commit
    older = ", differs from installed" if commit and commit != installed else ""
    return f"  {name:<20} {said}{older}"


def describe_sessions(plugin: Path, rows: list | None, only: frozenset[Path] | None = None) -> list[str]:
    """`only` None is the owner's view of every fleet with live sessions; else just the fleets at those roots."""
    if rows is None:
        return ["The sessions could not be listed (claude agents)."]
    fleets = live_fleets(rows)
    if only is not None:
        fleets = {key: found for key, found in fleets.items() if key[0] in only}
    installed = (git(plugin, "rev-parse", "HEAD") or "")[:12]  # asked of git: record.commit_of keeps its first answer
    lines = []
    for (fleet_root, epic), found in sorted(fleets.items()):
        lines.append(f"fleet {epic}: the commit whose skills and hook list each session loaded")
        lines += [session_line(installed, name, loaded(fleet_root, name, session)) for name, session in sorted(found, key=str)]
    return lines or ["No live sessions of a fleet."]


def scope(root: Path | None) -> frozenset[Path] | None:
    """Every fleet for the owner's own terminal; for anybody else the one in hand, other fleets' names are not theirs."""
    import caller  # here and below: the session start hook imports this module and must not pay for it

    if caller.who(root).kind == "owner":
        return None
    return frozenset({root.resolve()} if root else ())


# --- doing it ---------------------------------------------------------------------------------------------------------

JOURNAL, LOCK = "sdlc-update.json", "sdlc-update.lock"
LOCK_TRIES = 10
HALF_DONE = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "BISECT_LOG")
INPUTS = {"Bash": {"command": "git status"}, "Write": {"file_path": "notes.md", "content": ""},
          "Edit": {"file_path": "notes.md", "old_string": "a", "new_string": "b"}, "SendMessage": {"to": "nobody", "message": "trial"},
          "Skill": {"skill": "none"}}


class Refusal(Exception):
    """One sentence that says why nothing changed."""


def git_dir_file(root: Path, name: str) -> Path:
    return root / str(git(root, "rev-parse", "--git-path", name))


def journal(root: Path) -> Path:
    return git_dir_file(root, JOURNAL)


@contextlib.contextmanager
def locked(root: Path) -> Generator[None, None, None]:
    """One update at a time; the lock goes with the process, so a killed run frees it."""
    with git_dir_file(root, LOCK).open("a") as handle:
        for left in range(LOCK_TRIES - 1, -1, -1):  # the watcher holds it shared for an instant while it looks
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if not left:
                    raise Refusal("Another update of this plugin runs now; nothing was done.") from None
                time.sleep(0.1)
        yield


def under_way(root: Path) -> str | None:
    """"running" while an update holds the lock, "stopped" when one left its journal behind, else None."""
    if not is_checkout(root):
        return None
    try:
        with git_dir_file(root, LOCK).open() as handle:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        pass  # no update ever ran here
    except OSError:
        return "running"
    return "stopped" if journal(root).exists() else None


def unfit(root: Path) -> str | None:
    """Why this checkout is not one an update may move; None when it is clean and on the default branch."""
    target = upstream(root)
    if target is None:
        return "the origin's default branch is unknown here (git remote set-head origin --auto sets it)"
    name = target.rsplit("/", 1)[-1]
    if any(git_dir_file(root, mark).exists() for mark in HALF_DONE):
        return "a merge, rebase or similar is unfinished there"
    if git(root, "symbolic-ref", "-q", "HEAD") != f"refs/heads/{name}":
        return f"the checkout is not on {name}, the origin's default branch"
    if git(root, "status", "--porcelain", "--untracked-files=normal") != "":
        return "the checkout has changes of its own (git status lists them)"
    listed = git(root, "ls-files", "-v")
    if listed is None or any(line[0].islower() or line[0] == "S" for line in listed.splitlines()):
        return "git was told to overlook changes to some of its files (assume-unchanged or skip-worktree)"
    return None


def refused_update(root: Path, why: str) -> Refusal:
    return Refusal(f"Not updated, nothing changed: in {root} {why}.")


def last_line(text: str) -> str:
    return (text.strip().splitlines() or ["no message"])[-1]


def fetch(root: Path) -> None:
    done = subprocess.run(["git", "-C", str(root), "fetch", "-q", "origin"], capture_output=True, text=True, timeout=300, check=False,
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if done.returncode:
        raise refused_update(root, f"the origin could not be fetched ({last_line(done.stderr)})")


def trial_env(folder: Path, scratch: Path) -> dict:
    """No fleet, no session, a data folder of its own, and no network for git."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SDLC_", "CLAUDE", "GIT_"))}
    data = scratch / "data"
    data.mkdir(exist_ok=True)
    (data / "plugin-fetch.at").touch()  # the session start hook would otherwise start a fetch that outlives the trial
    return {**env, "SDLC_DATA_DIR": str(data), "CLAUDE_PLUGIN_ROOT": str(folder), "PYTHONDONTWRITEBYTECODE": "1",
            "GIT_ALLOW_PROTOCOL": "none", "GIT_TERMINAL_PROMPT": "0"}


def drain(process: subprocess.Popen) -> bool:
    """Collect a killed hook's output; False when a process that left its group still holds the pipes."""
    try:
        process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        for stream in (process.stdin, process.stdout, process.stderr):
            with contextlib.suppress(OSError):
                if stream:
                    stream.close()
        process.wait(timeout=5)
        return False
    return True


def run_hook(hook: dict, event: dict, env: dict) -> str | None:
    """What is wrong with this hook's answer to a harmless event; None when nothing is. Its whole process group ends with it."""
    limit = hook.get("timeout", 60)
    process = subprocess.Popen(hook["command"], shell=True, cwd=event["cwd"], env=env, text=True, errors="replace",
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    out, err, late = "", "", False
    try:
        out, err = process.communicate(json.dumps(event), timeout=limit)
    except subprocess.TimeoutExpired:
        late = True
    finally:
        with contextlib.suppress(OSError):
            os.killpg(process.pid, signal.SIGKILL)
        closed = drain(process)
    if not closed:
        return "it left a process that holds its output open"
    if late:
        return f"no answer in the {limit} seconds hooks.json gives it"
    if process.returncode != 0 or "Traceback" in err:
        return f"exit {process.returncode}: {last_line(err.strip() or out)}"
    if re.search(r'"(?:permissionDecision|decision)"\s*:\s*"(?:deny|ask|block)"', out):
        return "it refused a harmless event"
    return None


def trial(plugin: Path, folder: Path) -> list[str]:
    """Run every hook that `folder`'s hooks.json names, once for each tool it matches; one line per hook that fails.
    `plugin` is the checkout on trial and `folder` the files to run: a copy before the move, the checkout after it."""
    try:
        events = json.loads((folder / "hooks" / "hooks.json").read_text())["hooks"]
        named = [(event, tool, hook) for event, groups in events.items() for group in groups
                 for tool in (group.get("matcher") or "").split("|") for hook in group["hooks"]]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return [f"hooks.json of {plugin} cannot be read: {exc}"]
    failed = []
    with tempfile.TemporaryDirectory(prefix="sdlc-trial-") as made:
        scratch = Path(made).resolve()
        env = trial_env(folder, scratch)
        for name, tool, hook in named:
            event = {"hook_event_name": name, "session_id": "sdlc-update-trial", "cwd": str(scratch), "source": "startup",
                     "permission_mode": "default", "transcript_path": os.devnull, "prompt": "hello",
                     "tool_name": tool, "tool_input": INPUTS.get(tool, {}), "tool_response": {}}
            if wrong := run_hook(hook, event, env):
                failed.append(f"{name} {tool}".strip() + f": {wrong}")
    return failed


def tried_copy(root: Path, commit: str) -> list[str]:
    """The trial of a commit that the checkout has not moved to, from a throwaway archive of it."""
    import tarfile

    with tempfile.TemporaryDirectory(prefix="sdlc-next-") as made:
        folder = Path(made).resolve()
        packed = folder / "next.tar"
        if git(root, "archive", "--format=tar", f"--output={packed}", commit, timeout=120) is None:
            return [f"{commit} could not be unpacked"]
        with tarfile.open(packed) as archive:
            archive.extractall(folder / "tree")  # git's own archive of the plugin
        return trial(root, folder / "tree")


def tried_in_place(root: Path) -> list[str]:
    try:
        return trial(root, root)
    except Exception as exc:  # noqa: BLE001 - whatever stops the check after a move counts as a failure of the new code
        return [f"the check could not run: {exc}"]


def settle(root: Path, lines: list[str]) -> None:
    """Say where an update that did not end stopped. It never moves anything: only the run that moved HEAD may go back."""
    try:
        noted = json.loads(journal(root).read_text())
        start, end = str(noted["from"]), str(noted["to"])
    except FileNotFoundError:
        return
    except (OSError, ValueError, KeyError, TypeError):
        start, end = "", ""
    head = git(root, "rev-parse", "HEAD")
    if why := unfit(root):
        raise refused_update(root, f"an update from {start[:12]} to {end[:12]} stopped while it was under way, and {why}; "
                                   "look with git status before you put anything back")
    if head == end:
        if failed := tried_in_place(root):
            raise Refusal(f"An update stopped after the files moved, and the new code fails: {'; '.join(failed)}. Nothing was "
                          f"moved back: git -C {root} reset --keep {start[:12]} returns to the commit before.")
        lines.append(f"An update to {end[:12]} stopped after the files moved; its hooks were tried now and answer.")
    elif head == start:
        lines.append(f"An update to {end[:12]} stopped before the files moved.")
    else:
        lines.append("An update stopped at some point; the checkout has moved since and is clean.")
    journal(root).unlink()


def go_back(root: Path, start: str, end: str) -> str:
    """Called only by the run that moved HEAD from `start` to `end`, under its lock."""
    if git(root, "rev-parse", "HEAD") == end and unfit(root) is None and git(root, "reset", "--keep", start) is not None:
        journal(root).unlink()
        return f"It went back to {start[:12]}."
    return (f"It did not go back: the checkout changed while the update ran. When your work is safe, "
            f"git -C {root} reset --keep {start[:12]} returns to the commit before.")


def move(root: Path, start: str, end: str) -> None:
    """Fast-forward, try the hooks in place, and go back when they fail."""
    if why := unfit(root):  # asked again: the fetch and the trial took a while
        raise refused_update(root, why)
    if git(root, "rev-parse", "HEAD") != start:
        raise refused_update(root, "HEAD moved while the new commit was tried")
    journal(root).write_text(json.dumps({"from": start, "to": end}) + "\n")
    done = subprocess.run(["git", "-C", str(root), "-c", f"core.hooksPath={os.devnull}", "merge", "--ff-only", "--no-overwrite-ignore",
                           "-q", end], capture_output=True, text=True, timeout=300, check=False)
    if done.returncode:
        why = done.stderr.strip()
        if git(root, "rev-parse", "HEAD") == start and unfit(root) is None:
            journal(root).unlink()
        raise refused_update(root, f"git did not move the files: {why}")
    if failed := tried_in_place(root):
        raise Refusal(f"The new code failed after the move: {'; '.join(failed)}. {go_back(root, start, end)}")
    journal(root).unlink()


def clones(rows: list | None, only: frozenset[Path] | None) -> list[Path]:
    """The agents' clones of the fleets with live sessions that this caller may see."""
    from fleet_core import load_fleet, repo_dir

    found = []
    for fleet_root, _ in live_fleets(rows or []):
        if only is None or fleet_root in only:
            with contextlib.suppress(Exception, SystemExit):  # a fleet file that cannot be read (BadFleet) has no clones to count
                found += [repo_dir(fleet_root, a) for a in load_fleet(fleet_root)["agents"]]
    return sorted({f for f in found if (f / ".sdlc" / "state.json").exists()})


def green(folders: list[Path]) -> list[Path]:
    """Those with a green record that speaks for their tree, as the code loaded now sees it."""
    import check

    found = []
    for folder in folders:
        with contextlib.suppress(Exception):
            if check.recorded_green(folder):
                found.append(folder)
    return found


def green_under(plugin: Path, folders: list[Path]) -> list[str] | None:
    """The same question put to the code now on disk, in a process of its own; None when it gives no answer."""
    code = ("import json,sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import plugin_update; "
            "print(json.dumps([str(f) for f in plugin_update.green([Path(a) for a in sys.argv[2:]])]))")
    try:
        done = subprocess.run(["python3", "-I", "-c", code, str(plugin / "scripts"), *map(str, folders)], capture_output=True, text=True,
                              timeout=300, check=True, cwd=plugin)
        return json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def record_lines(plugin: Path, before: list[Path]) -> list[str]:
    if not before:
        return []
    after = green_under(plugin, before)
    if after is None:
        return ["Whether the green check records still hold could not be asked: run one new check in each open clone."]
    lost = len(before) - len(after)
    if not lost:
        return [f"The {counted(len(before), 'green check record')} of the open clones still hold."]
    return [f"{counted(lost, 'green check record')} no longer hold: each open clone needs one new check."]


def older_lines(plugin: Path, rows: list | None, only: frozenset[Path] | None) -> list[str]:
    if rows is None:
        return ["The sessions could not be listed: any that runs may have the older skills until its next start."]
    installed = (git(plugin, "rev-parse", "HEAD") or "")[:12]
    lines = []
    for (fleet_root, epic), found in sorted(live_fleets(rows).items()):
        older = sorted(name for name, session in found if loaded(fleet_root, name, session) != installed)
        if older and (only is None or fleet_root in only):
            lines.append(f"Older skills and hook list in fleet {epic}: {', '.join(older)}.")
    if lines:
        lines.append("A wake that starts a stopped session loads the new ones; a session that stays running keeps the old "
                     "until it next starts, or /reload-plugins in it. Nobody was restarted.")
    return lines


def update(root: Path, rows: list | None = None, only: frozenset[Path] | None = None) -> tuple[int, list[str]]:
    """(exit code, what to say). Everything imported here is loaded before the files move."""
    lines: list[str] = []
    try:
        if not is_checkout(root):
            raise Refusal(describe_code(root)[0])
        with locked(root):
            settle(root, lines)
            if why := unfit(root):
                raise refused_update(root, why)
            fetch(root)
            target, start = str(upstream(root)), str(git(root, "rev-parse", "HEAD"))
            end = str(git(root, "rev-parse", target))
            if git(root, "rev-list", f"{end}..{start}") != "":
                raise refused_update(root, "the checkout has commits the origin lacks")
            if start == end:
                return 0, [*lines, f"Already up to date at {start[:12]}."]
            if failed := tried_copy(root, end):
                raise refused_update(root, f"the new commit {end[:12]} fails its trial: {'; '.join(failed)}")
            titles, others = arrived(root, f"{start}..{end}")
            before = green(clones(rows, only))
            move(root, start, end)
    except Refusal as why:
        return 1, [*lines, str(why)]
    except (OSError, subprocess.SubprocessError) as exc:  # a git that hangs or a full disk
        return 1, [*lines, f"The update stopped: {exc}. fleet.py plugin --update says where the checkout stands."]
    brought = counted(len(titles), "merged pull request") + (f" and {counted(others, 'other commit')}" if others else "")
    return 0, [*lines, f"Updated {start[:12]} to {end[:12]}: {brought}. Hooks and scripts are new in every session now.",
               *older_lines(root, rows, only), *record_lines(root, before)]


STARTED_FIRST = ("scripts/dispatch.py", "hooks/hooks.json")  # a hook that reads one of these half written has nothing left to refuse with


def quiet_moment(root: Path) -> list[str]:
    target = upstream(root)
    changed = (git(root, "diff", "--name-only", f"HEAD..{target}", "--", *STARTED_FIRST) or "").split()
    if not changed:
        return []
    return [f"This update changes {' and '.join(changed)}, which every hook starts from: run it while no agent works."]


def preview(root: Path) -> list[str]:
    """What `--update --run` would do, from local refs."""
    lines = describe_code(root)
    if not is_checkout(root):
        return lines
    if why := unfit(root):
        return [*lines, f"--update --run would refuse: in {root} {why}."]
    return [*lines, *quiet_moment(root), "--update --run would fetch, try the new commit's hooks, fast-forward, try them again, and go back if they fail."]


def command(root: Path | None, args: list[str]) -> int:
    import caller

    if set(args) - {"--update", "--run"} or ("--run" in args and "--update" not in args):
        print("usage: fleet.py plugin [--update [--run]]")
        return 2
    if "--update" not in args:
        lines = [*describe_code(PLUGIN), *describe_sessions(PLUGIN, caller.look().sessions(), scope(root)), CHANGES]
        code = 0
    elif "--run" not in args:
        code, lines = 0, [*preview(PLUGIN), CHANGES]
    else:
        code, lines = update(PLUGIN, caller.look().sessions(), scope(root))
    print("\n".join(lines))
    return code
