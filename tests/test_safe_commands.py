"""Rows for both safety hooks, run as the hooks run them: for each slice the answers that must hold, and the harmless commands next to
them that must keep passing. Run: python3 -m unittest discover -s tests."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest

from test_guard_table import ROOT, Fleet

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
    # reading lines that were refused on main
    "ls docs/design tests | head -90; cat scripts/prlink.py scripts/reviewrec.py; sed -n 200,250p scripts/land_tree.py",
    'sed -n 30,140p scripts/guard.py; cat tests/test_one_check.py | head -120; head -80 tests/test_check_bounds.py; cat scripts/reviewrec.py; ls docs/design; grep -rn "tree_hash\\\\|mark_checked\\\\|record_review" tests scripts/land_tree.py | cut -c1-170',
    "cat > note.txt <<'EOF'\nls docs/design tests | head -90; cat scripts/prlink.py scripts/reviewrec.py; sed -n 200,250p scripts/land_tree.py\nEOF\nls docs; wc -l note.txt",
)
UNSAFE_READS = rows(
    "refused", "guard", "agent",
    "ls docs; python3 scripts/reviewrec.py", "grep -l x scripts/reviewrec.py | sh", "cat scripts/reviewrec.py | cut -c1-9 | python3",
    "head -5 scripts/reviewrec.py; ./scripts/reviewrec.py", "grep x scripts/reviewrec.py > run.py",
    "cat > run.py <<'EOF'\nimport reviewrec\nEOF\ncat scripts/reviewrec.py",
    "cat > note.txt <<'EOF'\nx\nEOF\npython3 scripts/reviewrec.py",
    "cat > note.txt <<EOF\n$(python3 scripts/reviewrec.py)\nEOF",
    "cat > peer-docs/x.txt <<'EOF'\nreviewrec.py\nEOF\nls .sdlc/state.json > .sdlc/state.json",
)

# ---- slice 2: git, and where a write lands
SLICE2 = rows(
    "refused", "isolate", "agent",
    "git -C <other> pull", "git -C <other> update-ref refs/heads/main HEAD", "git -C <other> stash",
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
    "dd if=notes.md of=conf.js", "cp -t peer-docs notes.md", "rsync -a --delete sub/ ./",
    "git -C <other> symbolic-ref HEAD refs/heads/x", "git -C <other> reflog expire --all", "git config -f <other>/x a.b c",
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
    "git -C <other> clean -n", "git -C <other> symbolic-ref HEAD", "git -C <other> reflog", "git config -f <other>/x --get a.b", "git pull", "git fetch origin", "git stash", "git config user.name x", "git tag v1",
    "git remote add github git@example.invalid:o/r.git", "git restore notes.md", "git add -A",
    "rm -rf docs", "rm conf.js", "rm peer-docs", "rm -f .gitignore", "cp notes.md .gitignore", "tee .sdlc/context.md",
    "cp notes.md .sdlc/plan.md", "mkdir -p .sdlc/tmp", "mkdir -p .claude/commands", "sed -i '' s/a/b/ docs/a.md",
    "rsync -a --exclude node_modules sub/ docs/", "cat .git/config", "cp .git/config docs/copy", "cp notes.md docs/y",
    "find . -name '*.pyc' -delete", "find docs -type f -exec wc -l {} \\;", "find <other> -name x",
    "find <other> -type f -print | head", "git worktree add .wt/x main", "git worktree add ../wt-x", "git worktree list",
)
STASH = rows(
    "refused", "isolate", "agent",
    "git stash pop", "git stash apply", "git stash apply stash@{0}", "git stash drop", "git stash clear", "git stash branch x",
    "git stash \"pop\"", "cd sub && git stash pop", "git -C <own> stash drop", "git -C . --work-tree=/tmp stash pop",
)
KEEP_STASH = rows(
    "passes", "isolate", "agent",
    "git stash list", "git stash show -p stash@{0}", "git commit -am wip", "git status", "git stash", "git stash -u",
    "git stash push -u -m x", "git stash -m drop", "git stash save pop", "git stash create", "git stash store -m x HEAD",
    "git stash apply 0123456789abcdef0123456789abcdef01234567",
)

# ---- slice 3: pushes, and text that only names things
SLICE3 = (
    rows("refused", "guard", "outside",
         "git push origin \"+main\"", "git push \"-f\" origin x", "git push origin x && git push origin \"+main\"")
    + rows("refused", "guard", "orchestrator",
           "git push origin main", "git push origin HEAD:main", "git push origin refs/heads/main", "git push origin HEAD:refs/heads/main",
           "git push", "git push origin", "git push origin HEAD", "git push origin :main", "git push origin --delete main",
           "git push --all origin", "git push --mirror origin", "git push origin 'refs/heads/*:refs/heads/*'",
           "sh -c 'git push origin main'", "git -C <own> push origin feature:main", "git push origin feature && git push origin main",
           "git push origin feature\ngit push origin main")
    + rows("passes", "guard", "orchestrator",
           "git push --follow-tags origin feature", "git push --format=x origin feature")
)
# found by the review: a `#` inside a word is no comment, and a backslash in a comment joins nothing
REVIEWED3 = rows(
    "refused", "guard", "outside",
    "git push origin x#y \"+main\"", "# note \\\ngit push --force origin x", "echo a \\\\\ngit push -f origin x",
    "git push origin x --fo\\\nrce", "bash -c 'echo # \\\ngit push --force origin x'",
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
REVIEWED2 = rows(
    "refused", "isolate", "agent",
    "rm x#y .git", "touch x" + "{a,b}" * 20,
)
KEEP_REVIEWED2 = rows(
    "passes", "isolate", "agent",
    "git -C <other> tag > tags.txt", "git -C <other> config user.name > name.txt", "perl -Mstrict -ne 'print' .git/config",
    "rsync -a --exclude .git ./ docs/", "rsync -a --exclude=.git ./ docs/", "git" + " --git-dir=x" * 30 + " log",
)
DELETES = rows(
    "refused", "guard", "orchestrator",
    "git push origin feature && git push origin --delete old", "git push origin feature && git push origin :old",
    "# note \\\ngit push origin \\\n  --delete old", "# note \\\ngit push origin \\\n  :old",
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

    def test_a_write_of_what_gates_an_agent_is_refused(self) -> None:
        self.assert_table(SLICE1 + UNSAFE_READS + rows("refused", "guard", "agent",
                                                       "python3 -c 'from pathlib import Path; Path.replace(Path(\"t\"), \"../../.sdlc/fleet.json\")'"))


class Landing(Hooks):
    def test_neighbours_keep_their_answer(self) -> None:
        self.assert_table(KEEP2)

    def test_a_write_outside_or_on_control_files_is_refused(self) -> None:
        self.assert_table(SLICE2)


class Reviewed(Hooks):
    def test_forms_the_review_found(self) -> None:
        self.assert_table(REVIEWED3 + REVIEWED2)

    def test_neighbours_keep_their_answer(self) -> None:
        self.assert_table(KEEP_REVIEWED2)

    def test_a_denial_is_not_hidden_behind_an_earlier_question(self) -> None:
        for command in ("echo x > /etc/foo; echo x > .git/config", "find /etc -delete; rm -rf .git", "touch /etc/foo; rm -rf .git"):
            event = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.own), "permission_mode": "default"}
            out = subprocess.run([sys.executable, str(ROOT / "scripts" / "isolate.py")], input=json.dumps(event), capture_output=True,
                                 text=True, env=self.role("agent"), check=False)
            self.assertEqual(json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"], "deny", command)


class Arrivals(Hooks):
    """Folders that bring control files, and more names than are judged one by one."""

    def setUp(self) -> None:
        super().setUp()
        for name in ("src/.claude/settings.json", "src/.sdlc/state.json", "src/.git/config", "set/settings.json/x", "set/settings.json.d"):
            (self.own / name).parent.mkdir(parents=True, exist_ok=True)
            (self.own / name).write_text("{}")
        for folder in (".aaa", "many"):
            (self.own / folder).mkdir()
            for number in range(150):
                (self.own / folder / f"f{number:03}").write_text("")
        shutil.rmtree(self.own / ".claude")
        (self.own / "sub" / ".claude").mkdir()

    def test_what_arrives_or_is_removed_is_still_judged(self) -> None:
        words = ",".join(f"a{number}" for number in range(101))
        self.assert_table(rows(
            "refused", "isolate", "agent",
            "cp -R src/.claude .", "cp -r src/.claude src/.sdlc .", "rm -rf .[a-z]*/*", "rm -rf <own>/../*",
            "rsync -a --include='.git/***' --exclude='*' src/ .", "rsync -a --include=.git --exclude=.git src/ .",
            "rsync -a --filter='+ .git' --exclude=.git src/ .", "rsync -af '+ .git' --exclude=.git src/ .",
            "rsync -a --exclude=.git/ src/ .", "rsync -a --exclude=settings.json/ src/.claude/ sub/.claude/", f"cp set/{{settings.json,{words}}} docs/",
            f"rm -rf {{.git,{words}}} x",
        ))

    def test_neighbours_keep_their_answer(self) -> None:
        self.assert_table(rows(
            "passes", "isolate", "agent",
            "rm -f many/*", "rm -rf many/* .aaa/*", "rsync -a --exclude=.git/ src/ docs/", "rsync -a --exclude=/.git src/ docs/",
            "rsync -a --exclude='.git*' src/ docs/", "rsync -a --filter=':- .gitignore' --exclude=.git src/ docs/",
            "rsync -a --exclude=.git --include='*.md' src/ docs/", "cp many/* docs/", "rsync -a --exclude .git src/ docs/", "cp -R src/.claude docs/",
        ))


# ---- lines of everyday work, and the commands next to them that stay refused
JOB = "T=$CLAUDE_JOB_DIR/tmp; "
NAMED = (
    rows("passes", "isolate", "orchestrator",
         JOB + "cd $T/w; git fetch -q origin", "T=<own>; cd $T; git fetch -q origin", "T=<own>\ncd \"${T}\"\ngit pull",
         "W=$CLAUDE_JOB_DIR/tmp/w; git worktree add -q --detach $W HEAD", JOB + "W=$T/w; git -C $W tag v1",
         "cd $T/w; git fetch -q origin", "git -C $X pull", "git -C \"$X\" tag v1", "git worktree add -q --detach $W HEAD",
         "for d in a b; do git -C $d pull; done", "T=<own>; T=<other>; git -C $T tag v1", "git config -f $F a.b c",
         "for T in <other>; do git -C $T stash; done", "false && T=<other>; git -C $T tag v1")
    + rows("refused", "isolate", "agent",
           "T=<other>; cd $T; git tag x", "T=<other>; git -C $T pull", "T=<other>\ncd \"$T\"\ngit add -A",
           "T=<other>; rm -rf $T/.git", "T=<other>; git -C ${T} config user.name x", "export T=<other> && git -C $T stash",
           "T=<other>; echo x > $T/models.js", "PWD=<own>; cd <other>; rm -rf $PWD/docs", "T=<other>; find $T -delete", "A=<other>; B=$A; git -C $B tag x")
)
FETCH = (
    rows("passes", "isolate", "agent",
         "git -C <other> fetch", "git -C <other> fetch -q", f"cd {ROOT} && git fetch -q", "git -C <other> fetch --all --prune --tags",
         "git -C <other> fetch origin main", "git -C <other> fetch origin +main:refs/remotes/origin/main 2>&1",
         'git -C <other> fetch -qp --no-tags origin "$base"')
    + rows("refused", "isolate", "agent",
           "git -C <other> fetch origin +main:refs/heads/x", "git -C <other> fetch . main:main", "git -C <other> fetch --prune-tags",
           "git -C <other> fetch -u origin", "git -C <other> fetch --update-head-ok origin", "git -C <other> fetch origin tag v1",
           "git -C <other> fetch --upload-pack=x .", "git -C <other> fetch --refmap=+refs/heads/*:refs/heads/* origin main",
           'git -C <other> fetch origin "$B:$B"', "git -C <other> fetch --refmap +main:refs/heads/x origin main",
           "git -C <other> fetch --upload-pac=x .", "git -C <other> fetch --depth 1 origin")
)
SED_LINE = """sed -i '' "s|f(F, 'b'), 12 / 5|abs(f - 12 / 5) < 1e-9|" notes.md"""
QUOTED_REDIRECT = (
    rows("passes", "isolate", "agent", SED_LINE, """sed -i '' "s|f(F, 'b') - 12 / 5|abs(f - 12 / 5) < 1e-9|" notes.md""")
    + rows("refused", "isolate", "agent", 'rm -rf "a>" .git "b"', 'rm "x >" <other>/x "y"', 'rm "< " .git "y"', 'rm -rf "a>" .git "b>"')
)
FINDS = (
    rows("passes", "isolate", "agent",
         *(f"find <other> -name x -exec {reader} {{}} +" for reader in ("grep -l y", "wc -l", "cat", "stat", "ls -l", "head -1", "du", "shasum")),
         "find <other> -type f -exec test -s {} \\;", "find <other> -execdir /bin/cat {} \\;", "find $D -type f -exec grep x {} +",
         "D=docs; find $D -exec rm {} \\;")
    + rows("refused", "isolate", "agent",
           "find <other> -exec grep x {} \\; -exec rm {} \\;", "find <other> -exec sh -c 'rm x' \\;", "find <other> -exec ./grep {} \\;",
           "find <other> -exec cat {} + -delete", "D=<other>; find $D -exec rm {} \\;")
)


class Everyday(Hooks):
    def role(self, name: str) -> dict:
        (self.home / "job" / "tmp" / "w").mkdir(parents=True, exist_ok=True)
        return {**super().role(name), "CLAUDE_JOB_DIR": str(self.home / "job")}

    def test_a_name_the_line_assigns_is_judged_by_its_value(self) -> None:
        self.assert_table(NAMED)

    def test_names_that_grow_each_other_are_left_as_written(self) -> None:
        sys.path.insert(0, str(ROOT / "scripts"))
        import shellread

        line = "V0=aaaaaaaaaaaaaaaa; " + "".join(f"V{n}=$V{n - 1}$V{n - 1}; " for n in range(1, 24)) + "echo $V23"
        self.assertLess(len(shellread.with_assigned(line)), 2 * len(line) + 5000)

    def test_a_fetch_writes_only_where_a_refspec_does(self) -> None:
        self.assert_table(FETCH)

    def test_a_redirect_sign_inside_quotes_is_text(self) -> None:
        self.assert_table(QUOTED_REDIRECT)

    def test_a_quoted_redirect_sign_does_not_split_a_word(self) -> None:
        sys.path.insert(0, str(ROOT / "scripts"))
        import isolate

        self.assertEqual(isolate.shell_words(SED_LINE), ["sed", "-i", "", "s|f(F, 'b'), 12 / 5|abs(f - 12 / 5) < 1e-9|", "notes.md"])
        self.assertEqual(isolate.shell_words('rm "x >" y "z" 2>&1 > out <in'), ["rm", "x >", "y", "z"])

    def test_a_find_that_only_reads_passes(self) -> None:
        self.assert_table(FINDS)


class BeforeInit(Hooks):
    """The source-edit rule sees the git verbs it saw before this branch."""

    def setUp(self) -> None:
        super().setUp()
        (self.own / ".sdlc" / "stack.json").unlink()

    def test_fetch_add_and_stash_edit_no_source(self) -> None:
        self.assert_table(rows("passes", "isolate", "agent", "cd gone && git add -A", "cd gone && git fetch -q", "cd gone && git stash"))
        self.assert_table(rows("refused", "isolate", "agent", "cd gone && git commit -m x", "cp notes.md docs/y"))


class SharedRepository(Hooks):
    """The clone has a linked worktree, so the stash is shared."""

    def setUp(self) -> None:
        super().setUp()
        # a real worktree: git's background maintenance prunes a made-up entry in the middle of a test
        subprocess.run([*GIT, "worktree", "add", "-q", "-b", "peer", str(self.home / "peer-tree")], cwd=self.own, check=True, capture_output=True)

    def test_reading_the_stash_passes(self) -> None:
        self.assert_table(KEEP_STASH)

    def test_changing_the_shared_stash(self) -> None:
        self.assert_table(STASH)


class LinkedWorktree(Hooks):
    """The clone is a linked worktree: `.git` is a file that points into the shared repository."""

    def setUp(self) -> None:
        super().setUp()
        (self.own / "tree").mkdir()
        (self.own / "tree" / ".git").write_text(f"gitdir: {self.own}/.git/worktrees/tree\n")
        (self.own / "module").mkdir()
        (self.own / "module" / ".git").write_text(f"gitdir: {self.own}/.git/modules/module\n")

    def test_the_stash_is_shared_from_a_linked_worktree_only(self) -> None:
        self.assert_table(rows("refused", "isolate", "agent", "cd tree && git stash pop", "git -C tree stash drop"))
        self.assert_table(rows("passes", "isolate", "agent", "cd module && git stash pop", "cd tree && git stash list", "cd tree && git stash"))


class OrchestratorPush(Hooks):
    def assert_push(self, expected: str, *commands: str) -> None:
        self.assert_table(rows(expected, "guard", "orchestrator", *commands))

    def git(self, *args: str) -> None:
        subprocess.run([*GIT, *args], cwd=self.own, check=True, capture_output=True)

    def test_a_bare_push_passes_only_where_git_cannot_reach_the_base(self) -> None:
        self.git("checkout", "-q", "-b", "feature")
        self.assert_push("passes", "git push", "git push origin --tags")
        for key, value in (("push.default", "matching"), ("remote.origin.push", "refs/heads/*"), ("remote.origin.mirror", "true")):
            with self.subTest(setting=key):
                self.git("config", key, value)
                self.assert_push("refused", "git push")
                self.git("config", "--unset", key)

    def test_a_bare_push_of_a_branch_that_tracks_the_base_is_refused(self) -> None:
        self.git("remote", "add", "origin", str(self.own))
        self.git("fetch", "-q", "origin")
        self.git("checkout", "-q", "-b", "feature", "--track", "origin/main")
        self.git("config", "push.default", "upstream")
        self.assert_push("refused", "git push")

    def test_an_alias_or_plumbing_push_is_refused(self) -> None:
        self.assert_push("refused", "git -c alias.p=push p origin main", "git send-pack origin main")

    def test_without_a_readable_fleet_file_nothing_is_pushed(self) -> None:
        (self.home / "fleet" / ".sdlc" / "fleet.json").write_text("{")
        self.assert_push("refused", "git push origin feature")


class Pushes(Hooks):
    def test_neighbours_keep_their_answer(self) -> None:
        self.assert_table(KEEP3)

    def test_forced_and_base_pushes_are_refused(self) -> None:
        self.assert_table(SLICE3)


class TextOnly(Hooks):
    gates = ASKING

    def test_gated_commands_are_still_asked(self) -> None:
        self.assert_table(KEEP_TEXT)

    def test_text_that_only_names_them(self) -> None:
        self.assert_table(TEXT)


class RemoteDelete(Hooks):
    gates = DELETE_ASKS

    def test_neighbours_keep_their_answer(self) -> None:
        self.assert_table(KEEP_DELETES)

    def test_every_push_on_the_line(self) -> None:
        self.assert_table(DELETES)

    def test_a_delete_after_a_substitution_is_still_asked(self) -> None:
        self.assert_table(rows("refused", "guard", "outside",
                               "git push $(\necho origin\n) --delete old", 'git push "$(\necho origin\n)" :old'))


if __name__ == "__main__":
    unittest.main()
