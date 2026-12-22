#!/usr/bin/env python3
"""Point Formula/gtop-tui.rb at a new release and write the text of the Homebrew tap PR.

  update_formula.py FORMULA --version X.Y.Z --sha256 SHA --body OUT.md

Only the URL and SHA-256 of our source archive change. The Python resources are left alone; the PR text says
whether pyproject.toml asks for different ones. Run it in a clone that has the release tags.
"""
import argparse
import re
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = "cliecy/gtop-tui"
SOURCE = re.compile(r'^  url "https://github\.com/cliecy/gtop-tui/archive/refs/tags/v(\d+\.\d+\.\d+)\.tar\.gz"\n'
                    r'  sha256 "[0-9a-f]{64}"$', re.M)


def update(formula, version, sha256):
    """Return (old version, new formula text)."""
    found = SOURCE.findall(formula)
    if len(found) != 1:
        raise SystemExit(f"Expected one gtop-tui source URL with its SHA-256 in the formula, found {len(found)}")
    new = (f'  url "https://github.com/{REPO}/archive/refs/tags/v{version}.tar.gz"\n'
           f'  sha256 "{sha256}"')
    return found[0], SOURCE.sub(new, formula)


def requirements(pyproject):
    project = tomllib.loads(pyproject)["project"]
    return {"requires-python": project.get("requires-python"), "dependencies": sorted(project.get("dependencies", []))}


def body(old, version, sha256, before, after):
    lines = [f"Update gtop-tui from {old} to [{version}](https://github.com/{REPO}/releases/tag/v{version}).", "",
             f"SHA-256 of the tag's source archive: `{sha256}`.", ""]
    if before == after:
        lines.append(f"The Python requirements in `pyproject.toml` are the same as in {old}, so the `resource` "
                     "blocks are unchanged.")
    else:
        lines += ["⚠️ **The Python requirements changed, and this PR does not update the `resource` blocks or "
                  "`depends_on`.** Before merging, check them, for example with "
                  "`brew update-python-resources cliecy/tap/gtop-tui`.", "",
                  f"- {old}: `{before}`", f"- {version}: `{after}`"]
    return "\n".join(lines) + "\n"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("formula", type=Path)
    p.add_argument("--version", required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--body", type=Path, required=True)
    args = p.parse_args(argv)

    def pyproject(version):
        return subprocess.run(["git", "show", f"v{version}:pyproject.toml"], check=True,
                              stdout=subprocess.PIPE, text=True, cwd=Path(__file__).parent.parent).stdout

    old, text = update(args.formula.read_text(encoding="utf-8"), args.version, args.sha256)
    args.body.write_text(body(old, args.version, args.sha256, requirements(pyproject(old)),
                              requirements(pyproject(args.version))), encoding="utf-8")
    args.formula.write_text(text, encoding="utf-8")
    print(f"{old} -> {args.version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
