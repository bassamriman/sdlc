#!/usr/bin/env python3
"""What counts as a front-end file: review turns on the delivered-experience lenses, and check runs perf, only for these."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import state as st

FRONT_END = re.compile(
    r"\.(html?|css|scss|sass|less|jsx|tsx|vue|svelte|astro|mdx|jinja2?|j2|hbs|ejs|erb|twig|liquid|pug)$"
    r"|\.(png|jpe?g|gif|webp|avif|svg|ico|woff2?|ttf|otf)$"
    r"|(^|/)(templates|public|static)/"
    r"|(^|/)(routes|pages)/.+\.[cm]?[jt]s$"
    r"|(^|/)app/(.+/)?(page|layout|route)\.[jt]s$"
    r"|(^|/)(head|meta|robots|sitemap)\.[cm]?[jt]s$"
    r"|(^|/)(robots\.txt|sitemap[^/]*\.xml)$"
    r"|(^|/)(src|components|client|web|frontend|ui|assets)/.+\.[cm]?[jt]s$"
    r"|(^|/)(package\.json|package-lock\.json|pnpm-lock\.yaml|yarn\.lock|bun\.lockb?)$"
    r"|(^|/)(next|nuxt|vite|astro|svelte|webpack|rollup|esbuild|tailwind|postcss|babel)\.config\.[cm]?[jt]s$",
    re.IGNORECASE,
)


def is_front_end(path: str) -> bool:
    return FRONT_END.search(path) is not None


def changed(root: Path, base: str | None) -> list[str] | None:
    """Front-end files differing from base, untracked ones included; None when base cannot be compared, which is not "none"."""
    if not base or not st.git(root, "rev-parse", "--verify", "-q", f"{base}^{{commit}}"):
        return None
    listings = (("diff", "--name-only", "--no-renames", "-z", base, "--"), ("ls-files", "--others", "--exclude-standard", "-z"))
    runs = [subprocess.run(["git", *args], cwd=root, capture_output=True, text=True) for args in listings]
    if any(r.returncode for r in runs):
        return None
    listed = "".join(r.stdout for r in runs)
    return sorted({p for p in listed.split("\0") if p and not p.startswith(".sdlc/") and is_front_end(p)})


def main(argv: list[str]) -> int:
    files = changed(st.root(), argv[0] if argv else st.load().get("base_sha"))
    print("unknown base: treat the diff as front-end" if files is None else "\n".join(files) or "no front-end files")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
