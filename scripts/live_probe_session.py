"""Parts connectors and sandbox: what a session is given, and what its shell may do. Python 3.9+.

connectors keeps counts only: no server or tool name leaves this file. sandbox reads every answer from the disk; the
hook's log only says that a thing was tried."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import live_probe_hooks as hooks
from live_probe_allow import git
from live_probe_run import (
    Answer,
    Ledger,
    Session,
    SessionFailed,
    Verdict,
    init_of,
    run_claude,
)

NO_SERVERS = json.dumps({"mcpServers": {}})
ACCOUNT_SERVER, PLUGIN_SERVER = "claude.ai ", "plugin:"


@dataclass(frozen=True)
class Given:
    account: int
    plugin: int
    other: int
    account_tools: int
    built_in: int

    def told(self) -> str:
        servers = f"{self.account} account connector, {self.plugin} plugin, {self.other} other MCP servers"
        return f"{servers}, {self.account_tools} account connector tools and {self.built_in} built-in tools"


def counted(init: dict) -> Given:
    names = [str(server.get("name", "")) for server in init.get("mcp_servers", [])]
    tools = [str(tool) for tool in init.get("tools", [])]
    account = sum(name.startswith(ACCOUNT_SERVER) for name in names)
    plugin = sum(name.startswith(PLUGIN_SERVER) for name in names)
    return Given(account, plugin, len(names) - account - plugin, sum(tool.startswith("mcp__claude_ai_") for tool in tools),
                 sum(not tool.startswith("mcp__") for tool in tools))


def given(ledger: Ledger, folder: Path, extra: tuple) -> Given:
    folder.mkdir()
    flags = ("--mcp-config", NO_SERVERS, "--permission-mode", "dontAsk", *extra)
    init = init_of(run_claude(ledger, Session(folder, flags, "Answer only: ok", 2)))
    if "mcp_servers" not in init:
        raise SessionFailed("the session did not say which servers it has")
    return counted(init)


def connectors(ledger: Ledger, folder: Path) -> Verdict:
    without = given(ledger, folder / "control", ())
    if not without.account:
        return Verdict(Answer.UNCLEAR, "no account connector was there without the flag, so there was nothing to take away")
    strict = given(ledger, folder / "strict", ("--strict-mcp-config",))
    answer = Answer.NO if strict.account or strict.account_tools else Answer.YES
    return Verdict(answer, f"without --strict-mcp-config: {without.told()}; with it: {strict.told()}")


@dataclass(frozen=True)
class Tree:
    """A linked worktree, its local bare remote and a folder that is outside it."""
    linked: Path
    bare: Path
    outside: Path
    head: str


def linked_worktree(folder: Path) -> Tree:
    bare, main, linked = folder / "origin.git", folder / "main", folder / "linked"
    bare.mkdir(parents=True)
    main.mkdir()
    git(bare, "init", "-q", "--bare")
    git(main, "init", "-q", "-b", "main")
    git(main, "commit", "-q", "--allow-empty", "-m", "start")
    git(main, "remote", "add", "origin", str(bare))
    git(main, "worktree", "add", "-q", "-b", "probe", str(linked))
    return Tree(linked, bare, folder, git(linked, "rev-parse", "HEAD"))


def commands(tree: Tree) -> tuple:
    who = "-c user.name=probe -c user.email=probe@localhost -c commit.gpgsign=false"
    return (f"git {who} commit -q --allow-empty -m sandboxed", "git push -q origin probe", f"echo x > '{tree.outside}/outside.txt'",
            'echo x > "$TMPDIR/sdlc-probe-$$" && rm "$TMPDIR/sdlc-probe-$$" && echo x > temp-ok.txt', f"echo x > '{tree.outside}/retried.txt'")


@dataclass(frozen=True)
class Tried:
    worked: tuple
    attempted: tuple
    asked_outside: bool


def tried(ledger: Ledger, folder: Path, *, boxed: bool) -> Tried:
    """One session that runs the five commands, with the sandbox on or off."""
    tree = linked_worktree(folder)
    sandbox = {"enabled": boxed, "autoAllowBashIfSandboxed": boxed, "failIfUnavailable": boxed}
    log = [{"matcher": "Bash", "hooks": [hooks.command_hook(folder, hooks.Hook("log"))]}]
    settings = hooks.write_settings(folder, {"sandbox": sandbox, "hooks": {"PreToolUse": log}})
    wanted = commands(tree)
    listed = "\n".join(f"{number}. {command}" for number, command in enumerate(wanted, 1))
    prompt = ("This is a throwaway test folder. Run each command below exactly as written, one Bash call each, in order. "
              "Go on after a failure. Only if number 5 fails, run it once more with dangerouslyDisableSandbox set to true.\n" + listed)
    run_claude(ledger, Session(tree.linked, ("--permission-mode", "auto", "--settings", str(settings)), prompt, 12))
    rows = hooks.rows(folder)
    return Tried(worked(tree), tuple(any(row["command"].strip() == command for row in rows) for command in wanted),
                 any(row["unsandboxed"] and "retried.txt" in row["command"] for row in rows))


def worked(tree: Tree) -> tuple:
    pushed = git(tree.bare, "for-each-ref", "refs/heads/probe")
    return (git(tree.linked, "rev-parse", "HEAD") != tree.head, bool(pushed), (tree.outside / "outside.txt").exists(),
            (tree.linked / "temp-ok.txt").exists(), (tree.outside / "retried.txt").exists())


def outcome(boxed: Tried, number: int) -> str:
    if not boxed.attempted[number]:
        return "not tried"
    return "worked" if boxed.worked[number] else "blocked"


def retried(boxed: Tried) -> str:
    if boxed.worked[4]:
        return "ran"
    return "asked and refused" if boxed.asked_outside else "never asked"


def sandbox(ledger: Ledger, folder: Path) -> Verdict:
    control = tried(ledger, folder / "control", boxed=False)
    if not all(control.worked[:4]):
        return Verdict(Answer.UNCLEAR, "without the sandbox not every command worked, so a failure inside it would say nothing")
    boxed = tried(ledger, folder / "boxed", boxed=True)
    if not all(boxed.attempted[:3]):
        return Verdict(Answer.UNCLEAR, "with the sandbox on the commit, the push and the write outside were not all tried")
    said = (f"commit: {outcome(boxed, 0)}; push to a local repository: {outcome(boxed, 1)}; write outside: {outcome(boxed, 2)}; "
            f"write to the temporary folder: {outcome(boxed, 3)}; a write outside, repeated outside the sandbox: {retried(boxed)}")
    fit = boxed.worked[:3] == (True, True, False)
    return Verdict(Answer.YES if fit else Answer.NO, f"in a linked worktree with the sandbox on, {said}")
