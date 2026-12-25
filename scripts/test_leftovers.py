"""One temporary folder per test run, removed when the run ends; a run that was killed hard leaves it, and the next run removes
it. Everything a run or the programs it starts put in the temporary folder lies inside. Not a test module. Python 3.9+."""
from __future__ import annotations

import atexit
import contextlib
import os
import re
import shutil
import signal
import tempfile
import time
from pathlib import Path

NAME = re.compile(r"sdlc-tests-(\d+)-[a-z0-9_]{8}")  # short: socket paths below it have about 104 bytes
OWNER = "owner"  # holds when the run's process started: a process number is used again
_claimed: dict = {}


def claim() -> Path:
    """This process's run folder, made on first use and set for tempfile and for every program started from here."""
    if not _claimed:
        import check  # here: it loads the whole fleet, which only a test run needs for this
        base = tempfile.gettempdir()
        for folder in abandoned(Path(base)):
            remove(folder)
        folder = Path(tempfile.mkdtemp(prefix=f"sdlc-tests-{os.getpid()}-", dir=base))
        _claimed.update(folder=folder, pid=os.getpid())
        atexit.register(release)
        with contextlib.suppress(ValueError):  # signals are the main thread's
            if signal.getsignal(signal.SIGTERM) == signal.SIG_DFL:
                signal.signal(signal.SIGTERM, ended)
        (folder / "owner.new").write_text(check.started_at(os.getpid()))
        os.replace(folder / "owner.new", folder / OWNER)  # whole or absent, never half
        tempfile.tempdir = os.environ["TMPDIR"] = str(folder)
    return _claimed["folder"]


def release() -> None:
    if _claimed.get("pid") == os.getpid():  # not a forked child, which shares the parent's folder
        remove(_claimed["folder"])


def ended(signum: int, _frame) -> None:
    release()
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


def abandoned(base: Path) -> list[Path]:
    """The run folders in `base` whose run is provably gone. Only real folders of this user with exactly the name form."""
    try:
        entries = list(os.scandir(base))
    except OSError:
        return []
    found = []
    for entry in entries:
        match = NAME.fullmatch(entry.name)
        if not match:
            continue
        with contextlib.suppress(OSError, OverflowError, ValueError):  # ValueError: a record that is not text
            if entry.is_dir(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_uid == os.getuid() \
                    and gone(int(match[1]), Path(entry.path)):
                found.append(Path(entry.path))
    return found


def gone(pid: int, folder: Path) -> bool:
    """No such process, or one that started at another time than the recorded one. Anything unknown reads as living."""
    import check
    if not check.alive(os.kill, pid):
        return True
    recorded, now = (folder / OWNER).read_text(), check.started_at(pid)
    return bool(recorded and now and recorded != now)


def remove(folder: Path) -> None:
    """Read-only folders are opened first; a program still writing gets a few more tries. Links are never followed."""
    for attempt in range(6):
        if folder.is_symlink() or not folder.is_dir():
            return
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return
        for parent, folders, _ in os.walk(folder):
            for path in [parent, *(os.path.join(parent, name) for name in folders)]:
                if not os.path.islink(path):
                    with contextlib.suppress(OSError):
                        os.chmod(path, 0o700)
        time.sleep(0.05 * attempt)
