"""Rows for both safety hooks, run as the hooks run them: for each slice the answers that must hold, and the harmless commands next to
them that must keep passing. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import subprocess
import unittest

from test_guard_table import Fleet

AUTO = {"push": "auto", "pr": "auto", "merge": "auto", "message": "auto", "branch_delete": "auto", "commit": "off", "record": "off"}
ASKING = {"commit": "off", "record": "off"}  # every other gate asks, the default
DELETE_ASKS = {**AUTO, "branch_delete": "ask"}
GIT = ("git", "-c", "user.name=t", "-c", "user.email=t@example.invalid")


def rows(expected: str, hook: str, role: str, *commands: str) -> tuple:
    return tuple((command, hook, role, expected) for command in commands)


def code(body: str) -> str:
    return f"python3 - <<'EOF'\n{body}\nEOF"


CONFIG = "../../.sdlc/fleet.json"
RECORD_WORD = "python3 -c 'open(\"notes.md\",\"w\").write(\"checked_hash\")'"

# ---- slice 1: what an agent is gated by
SLICE1 = rows(
    "refused", "guard", "agent",
    # the fleet's config and the record, in other letter case
    "python3 -c 'open(\"../../.sdlc/FLEET.JSON\",\"w\").write(\"{}\")'",
    code("import json\njson.dump({}, open(\"../../.SDLC/Fleet.json\", \"w\"))"),
    "echo x > .sdlc/STATE.JSON",
    # the same files replaced through pathlib
    f"python3 -c 'from pathlib import Path; Path(\"t\").replace(\"{CONFIG}\")'",
    f"python3 -c 'from pathlib import Path; Path(\"t\").rename(\"{CONFIG}\")'",
    f"python3 -c 'from pathlib import Path; Path(\"{CONFIG}\").rename(\"old\")'",
    code("from pathlib import Path\nPath(\"t\").replace(target=\".sdlc/state.json\")"),
    # a command that would run unseen behind a reader
    "cat scripts/reviewrec.py\npython3 scripts/reviewrec.py < p",
    "ls docs\n./scripts/reviewrec.py",
    "cat <<EOF | sh\npython3 scripts/reviewrec.py < p\nEOF",
    "cat <<'EOF' | bash\npython3 scripts/reviewrec.py < p\nEOF",
    "cat <<EOF\n$(python3 scripts/reviewrec.py < p)\nEOF",
    "grep -n '<<X' scripts/reviewrec.py\npython3 scripts/reviewrec.py\nX",
    # a folder the shell may resolve elsewhere
    f"cd sub && {RECORD_WORD}",
    f"cd ./nowhere && {RECORD_WORD}",
)
KEEP1 = rows(
    "passes", "guard", "agent",
    f"python3 -c 'print(open(\"{CONFIG}\").read())'",
    "python3 -c 'open(\"docs/Fleet.md\",\"w\").write(\"x\")'",
    "echo x > docs/State.json",
    f"python3 -c 'print(open(\"{CONFIG}\").read().replace(\"a\", \"b\"))'",
    f"python3 -c 'import json; print(json.load(open(\"{CONFIG}\"))[\"base\"].replace(\"-\", \"_\"))'",
    "cat scripts/reviewrec.py\ngrep -n def scripts/reviewrec.py",
    "git log --oneline\ncat scripts/reviewrec.py | head -5",
    "cat <<'EOF'\nnotes on reviewrec.py\nEOF",
    "cat <<'EOF' | grep note\nnotes on reviewrec.py\nEOF",
    "git commit -m \"one line\nand one about reviewrec.py\"",
    f"cd ./sub && {RECORD_WORD}",
    f"cd <own>/sub && {RECORD_WORD}",
    "cd sub && python3 -c 'print(1)'",
)

# ---- slice 2: git, and where a write lands
SLICE2 = rows(
    "refused", "isolate", "agent",
    "git -C <other> pull", "git -C <other> update-ref refs/heads/main HEAD", "git -C <other> fetch", "git -C <other> stash",
    "git -C <other> restore .", "git -C <other> clean -fd", "git -C <other> rm x", "git -C <other> mv x y",
    "git -C <other> config user.name x", "git -C <other> tag v1", "git -C <other> remote add a b", "git -C <other> submodule update",
    "git -C <other> add -A", "git -C <other> --no-pager pull", "git --git-dir <other>/.git pull",
    "git --git-dir=<other>/.git update-ref HEAD x", "git --work-tree <other> restore x", "cd <other> && git pull",
    "git config --global user.name x",
    # by where it lands
    "rm -rf .git", "rm -rf .claude", "rm -rf .sdlc", "rm -rf .", "rm -rf .g*", "mv .git old", "rm .sdlc/state.json",
    "cd .sdlc && rm state.json", "tee .git/config", "cp notes.md .git/config", "sed -i '' s/a/b/ .git/config",
    "cp notes.md .claude/settings.json", "tee .Claude/Settings.json", "echo x > .Claude/settings.local.json",
    "cp state.json .sdlc/", "cp notes.md docs/../../../peer/repo/x", "cp notes.md conf.js", "tee conf.js",
    "sed -i '' s/a/b/ conf.js", "cp notes.md peer-docs/", "rm -rf peer-docs/", "rm peer-docs/x.md",
    # find and worktrees outside the workspace
    "find <other> -delete", "find <other> -name x -exec rm {} \\;", "find ../../peer -execdir rm {} +",
    "find <other> -ok rm {} \\;", "find . -fprint <other>/list", "find .git -delete",
    "git worktree add <other>/wt", "git worktree add ../../peer/wt main", "git worktree add -b x <other>/wt",
)
KEEP2 = rows(
    "passes", "isolate", "agent",
    "git -C <other> log --oneline", "git -C <other> status", "git -C <other> stash list", "git -C <other> config --get user.name",
    "git -C <other> config user.name", "git -C <other> tag -l", "git -C <other> remote -v", "git -C <other> submodule status",
    "git -C <other> clean -n", "git pull", "git fetch origin", "git stash", "git config user.name x", "git tag v1",
    "git remote add github git@example.invalid:o/r.git", "git restore notes.md", "git add -A",
    "rm -rf docs", "rm conf.js", "rm peer-docs", "rm -f .gitignore", "cp notes.md .gitignore", "tee .sdlc/context.md",
    "cp notes.md .sdlc/plan.md", "mkdir -p .sdlc/tmp", "mkdir -p .claude/commands", "sed -i '' s/a/b/ docs/a.md",
    "rsync -a --exclude node_modules sub/ docs/", "cat .git/config", "cp .git/config docs/copy", "cp notes.md docs/y",
    "find . -name '*.pyc' -delete", "find docs -type f -exec wc -l {} \\;", "find <other> -name x",
    "find <other> -type f -print | head", "git worktree add .wt/x main", "git worktree add ../wt-x", "git worktree list",
)
STASH = rows(
    "refused", "isolate", "agent",
    "git stash", "git stash push -u -m x", "git stash pop", "git stash apply", "git stash drop", "git stash clear",
    "cd sub && git stash", "git -C <own> stash", "git stash -u",
)
KEEP_STASH = rows(
    "passes", "isolate", "agent",
    "git stash list", "git stash show -p stash@{0}", "git commit -am wip", "git status",
)

# ---- slice 3: pushes, and text that only names things
SLICE3 = (
    rows("refused", "guard", "outside",
         "git push origin \"+main\"", "git push \"-f\" origin x", "git push origin x && git push origin \"+main\"")
    + rows("refused", "guard", "orchestrator",
           "git push origin main", "git push origin HEAD:main", "git push origin refs/heads/main", "git push origin HEAD:refs/heads/main",
           "git push", "git push origin", "git push origin HEAD", "git push origin :main", "git push origin --delete main",
           "git push --all origin", "git push --mirror origin", "git push origin 'refs/heads/*:refs/heads/*'",
           "sh -c 'git push origin main'", "git -C <own> push origin feature:main", "git push origin feature && git push origin main")
    + rows("passes", "guard", "orchestrator",
           "git push --follow-tags origin feature", "git push --format=x origin feature")
)
KEEP3 = (
    rows("passes", "guard", "outside",
         "git push origin x && git push origin y", "git push --force-with-lease origin x", "git push origin x\necho \"+1\"",
         "git push -u origin feature")
    + rows("refused", "guard", "orchestrator",
           "git push --force origin feature", "git push --force-with-lease origin feature")
    + rows("passes", "guard", "orchestrator",
           "git push origin feature", "git push -u origin feature", "git push origin main:feature", "git push origin main-fix",
           "git push origin HEAD:feature", "git log origin/main", "echo \"git push origin main\"")
    + rows("refused", "guard", "agent",
           "echo x > .sdlc/state.json", "echo \"x && git push -f\" | sh", "git commit -m \"x\" && git push --force",
           "echo \"$(git push -f)\"", "echo ok; git push -f", "grep x f\ngit push -f")
)
# text that only names a record or a gated command, where the gates ask
TEXT = rows(
    "passes", "guard", "agent",
    "grep -rn \"state.py reviewed\" scripts", "grep -n \"state.py set checked_hash\" docs/x.md",
    "echo \"never write > .sdlc/state.json\"", "git commit -m \"say why; git push --force is refused\"",
    "echo \"a && gh pr merge 3\"", "grep -E \"x|git push\" docs/x.md", "echo \"after; git commit -m x\"",
    "git commit -m \"docs: the gate names state.json and trust.json\n(git push is asked)\"",
    "grep -n 'x; git push --force' docs/x.md | head -3",
)
KEEP_TEXT = rows(
    "refused", "guard", "agent",
    "git push origin agent", "gh pr merge 3", "git commit -m \"x\" && git push origin agent", "echo ok; gh pr create --fill",
    "grep x f && git push origin agent", "echo \"$(git push origin agent)\"", "echo \"x; git push origin agent\" | sh",
    "echo x > .sdlc/state.json", "echo ok\ngit push origin agent",
)
DELETES = rows(
    "refused", "guard", "orchestrator",
    "git push origin feature && git push origin --delete old", "git push origin feature && git push origin :old",
)
KEEP_DELETES = rows(
    "passes", "guard", "orchestrator",
    "git push origin feature && git push origin other", "git push origin main:feature",
)


class Hooks(Fleet):
    gates = AUTO

    def setUp(self) -> None:
        super().setUp()
        for command in (("init", "-q", "-b", "main"), ("commit", "-q", "--allow-empty", "-m", "base")):
            subprocess.run([*GIT, *command], cwd=self.own, check=True, capture_output=True)
        (self.home / "fleet" / ".sdlc").mkdir()
        (self.home / "fleet" / ".sdlc" / "fleet.json").write_text(json.dumps(
            {"name": "e", "base": "main", "agents": [{"name": "agent", "branch": "agent"}], "gates": self.gates}))

    def role(self, name: str) -> dict:
        if name != "outside":
            return self.environment(SDLC_AGENT_NAME=name)
        env = {k: v for k, v in self.environment().items() if not k.startswith("SDLC_") or k == "SDLC_DATA_DIR"}
        return {**env, "SDLC_GATES": ",".join(f"{k}={v}" for k, v in self.gates.items())}

    def assert_table(self, table: tuple) -> None:
        for name in dict.fromkeys(row[2] for row in table):
            # the shape Fleet.assert_rows reads: command, kind of session, answer, hook
            self.assert_rows(tuple((c, r, expected, hook) for c, hook, r, expected in table if r == name), self.role(name))


class Gated(Hooks):
    def test_neighbours_keep_their_answer(self) -> None:
        self.assert_table(KEEP1)

    @unittest.expectedFailure
    def test_what_an_agent_is_gated_by(self) -> None:
        self.assert_table(SLICE1)


class Landing(Hooks):
    def test_neighbours_keep_their_answer(self) -> None:
        self.assert_table(KEEP2)

    @unittest.expectedFailure
    def test_git_and_where_a_write_lands(self) -> None:
        self.assert_table(SLICE2)


class SharedRepository(Hooks):
    """The clone has a linked worktree, so the stash is shared."""

    def setUp(self) -> None:
        super().setUp()
        (self.own / ".git" / "worktrees" / "peer").mkdir(parents=True)

    def test_reading_the_stash_passes(self) -> None:
        self.assert_table(KEEP_STASH)

    @unittest.expectedFailure
    def test_changing_the_shared_stash(self) -> None:
        self.assert_table(STASH)


class Pushes(Hooks):
    def test_neighbours_keep_their_answer(self) -> None:
        self.assert_table(KEEP3)

    @unittest.expectedFailure
    def test_pushes_and_text(self) -> None:
        self.assert_table(SLICE3)


class TextOnly(Hooks):
    gates = ASKING

    def test_gated_commands_are_still_asked(self) -> None:
        self.assert_table(KEEP_TEXT)

    @unittest.expectedFailure
    def test_text_that_only_names_them(self) -> None:
        self.assert_table(TEXT)


class RemoteDelete(Hooks):
    gates = DELETE_ASKS

    def test_neighbours_keep_their_answer(self) -> None:
        self.assert_table(KEEP_DELETES)

    @unittest.expectedFailure
    def test_every_push_on_the_line(self) -> None:
        self.assert_table(DELETES)


if __name__ == "__main__":
    unittest.main()
