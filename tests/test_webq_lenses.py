"""The delivered-experience lenses: which files turn them on, and that review and the reviewer can reach them."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import frontend  # noqa: E402

REVIEW = (ROOT / "skills" / "review" / "SKILL.md").read_text()
LENSES = {"webperf": "webperf.md", "cls": "webperf.md", "seo": "seo.md", "a11y": "a11y.md"}


class FrontEndFileTests(unittest.TestCase):
    def test_markup_style_components_templates_assets_and_routes_are_front_end(self) -> None:
        for path in ("index.html", "a/site.scss", "src/App.tsx", "x/Card.vue", "x/Card.svelte", "mail/base.jinja",
                     "app/templates/mail.txt", "public/hero.webp", "fonts/inter.woff2", "src/routes/index.ts",
                     "app/blog/page.js", "pages/about.mdx", "public/robots.txt", "sitemap.xml", "src/head.ts", "next.config.js",
                     "src/components/Button.js", "src/App.ts", "package.json", "pnpm-lock.yaml", "tailwind.config.cjs", "webpack.config.js"):
            self.assertTrue(frontend.is_front_end(path), path)

    def test_back_end_files_are_not(self) -> None:
        for path in ("scripts/check.py", "api/routes/users.py", "go/main.go", "README.md", "db/0001.sql", "src/main.py"):
            self.assertFalse(frontend.is_front_end(path), path)


class ChangedSinceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.git("init", "-q", "-b", "main"), self.git("config", "user.email", "t@t.t"), self.git("config", "user.name", "t")
        (self.dir / "a.py").write_text("a\n")
        self.git("add", "."), self.git("commit", "-qm", "init")
        self.base = self.git("rev-parse", "HEAD").strip()

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.dir, check=True, capture_output=True, text=True).stdout

    def test_committed_and_untracked_files_both_count(self) -> None:
        (self.dir / "a.css").write_text("a\n")
        self.git("add", "."), self.git("commit", "-qm", "css")
        (self.dir / "new page.html").write_text("x\n")
        self.assertEqual(frontend.changed(self.dir, self.base), ["a.css", "new page.html"])

    def test_a_git_listing_that_fails_is_unknown_not_no_change(self) -> None:
        (self.dir / ".git" / "index").write_bytes(b"broken")
        self.assertIsNone(frontend.changed(self.dir, self.base))

    def test_unknown_base_is_reported_as_unknown_not_as_no_change(self) -> None:
        self.assertIsNone(frontend.changed(self.dir, "0" * 40))
        self.assertIsNone(frontend.changed(self.dir, None))


class LensWiringTests(unittest.TestCase):
    def test_each_lens_is_offered_and_points_at_an_existing_reference(self) -> None:
        for lens, name in LENSES.items():
            self.assertRegex(REVIEW, rf"--lenses [a-z0-9,]*\b{lens}\b", lens)
            self.assertIn(f"skills/arch/references/{name}", REVIEW, lens)
            self.assertTrue((ROOT / "skills" / "arch" / "references" / name).is_file(), name)

    def test_the_lenses_turn_on_from_the_script_and_the_reviewer_knows_the_layer(self) -> None:
        self.assertIn("scripts/frontend.py", REVIEW)
        self.assertIn("delivered experience", (ROOT / "agents" / "reviewer.md").read_text())

    def test_every_skill_stays_under_30_lines(self) -> None:
        for path in (ROOT / "skills").glob("*/SKILL.md"):
            self.assertLess(len(path.read_text().splitlines()), 30, str(path))


if __name__ == "__main__":
    unittest.main()
