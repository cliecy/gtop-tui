#!/usr/bin/env python3
"""Check a pull request against the merge bar in AGENTS.md.

Input: the JSON array from `gh api repos/{repo}/pulls/{n}/files` (filename, status, patch).
Output: one JSON object, {"verdict": ..., "reasons": [...]}, where verdict is
  ready    nothing in the rules stops it (CI and the review still have to pass),
  changes  the author has something small to fix,
  owner    the owner must decide (LICENSE, .github/, release scripts, the version),
  blocked  an external PR changes the version, which would publish a release.

The rules only look at file names and changed lines, never run PR code.
"""
import argparse
import fnmatch
import json
import re
import sys

VERSION_FILE = "src/gtop/__init__.py"
PROTECTED = [
    "LICENSE",
    ".github/*",
    # The review and release automation: a PR must not rewrite the rules it is checked by.
    "scripts/pr_gate.py",
    "scripts/pr_report.py",
    "scripts/prepare_release.py",
    "scripts/release_check.py",
    "scripts/update_formula.py",
]
# Files users would notice a change in.
USER_VISIBLE = ["src/gtop/*", "pyproject.toml"]
JUNK = ["uv.lock", ".venv/*", "dist/*", "build/*", "*.pyc", "*.DS_Store", ".claude/settings.local.json"]
CJK = re.compile(r"[\u4e00-\u9fff]")


def matches(name, patterns):
    return any(fnmatch.fnmatchcase(name, p) for p in patterns)


def added_bullets(patch):
    return [l[1:].strip() for l in (patch or "").splitlines()
            if l.startswith("+") and not l.startswith("+++") and l[1:].lstrip().startswith("- ")]


def changes_version(file):
    # GitHub leaves out the patch of very large or binary changes; then assume the worst.
    patch = file.get("patch")
    return not patch or re.search(r"^[+-]__version__\b", patch, re.M) is not None


def check(files, external, release=None, no_changelog=False):
    """release: X.Y.Z when this is the release PR for that version."""
    names = [f["filename"] for f in files]
    by_name = {f["filename"]: f for f in files}
    blocked, owner, changes = [], [], []

    if release:
        extra = [n for n in names if n not in (VERSION_FILE, "CHANGELOG.md")]
        if extra:
            owner.append("The release PR changes files a release should not touch: " + ", ".join(extra))
        if f'+__version__ = "{release}"' not in by_name.get(VERSION_FILE, {}).get("patch", "").splitlines():
            changes.append(f"The branch is named for {release}, but `__version__` does not become {release}.")
        if "CHANGELOG.md" not in names:
            changes.append("Move the Unreleased entries with `scripts/prepare_release.py prepare`.")
        return verdict(blocked, owner, changes)

    protected = [n for n in names if matches(n, PROTECTED)]
    if protected:
        owner.append("Touches files only the owner can approve: " + ", ".join(protected))

    if VERSION_FILE in names and changes_version(by_name[VERSION_FILE]):
        (blocked if external else owner).append(
            "Changes `__version__`. Merging that publishes a release, so only the release PR "
            "(branch `release/vX.Y.Z` in this repository) does it.")

    junk = [n for n in names if matches(n, JUNK)]
    if junk:
        changes.append("Remove generated or local files: " + ", ".join(junk))

    # A maintainer's `no-changelog` label says users cannot notice the change. Only the CHANGELOG rule is skipped.
    if not no_changelog and any(matches(n, USER_VISIBLE) for n in names):
        bullets = added_bullets(by_name.get("CHANGELOG.md", {}).get("patch"))
        has_zh = any(CJK.search(b) for b in bullets)
        has_en = any(not CJK.search(b) for b in bullets)
        if not (has_zh and has_en):
            changes.append("Add one line under both 未发布 (Chinese) and Unreleased (English) in CHANGELOG.md. "
                           "Start it with `内部：` / `Internal:` if users cannot notice the change.")

    return verdict(blocked, owner, changes)


def verdict(blocked, owner, changes):
    for name, reasons in (("blocked", blocked), ("owner", owner), ("changes", changes)):
        if reasons:
            return {"verdict": name, "reasons": blocked + owner + changes}
    return {"verdict": "ready", "reasons": []}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("files", help="JSON file from the pulls/{n}/files API, or - for stdin")
    p.add_argument("--external", action="store_true", help="the author is not a maintainer")
    p.add_argument("--release", metavar="X.Y.Z", help="the PR is the release PR for this version")
    p.add_argument("--no-changelog", action="store_true",
                   help="a maintainer labelled the PR no-changelog: users cannot notice the change")
    args = p.parse_args(argv)
    text = sys.stdin.read() if args.files == "-" else open(args.files, encoding="utf-8").read()
    data = json.loads(text)
    # `gh api --paginate --slurp` gives a list of pages.
    if data and isinstance(data[0], list):
        data = [f for page in data for f in page]
    print(json.dumps(check(data, args.external, args.release, args.no_changelog), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
