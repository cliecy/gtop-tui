#!/usr/bin/env python3
"""Prepare a gtop-tui release the way AGENTS.md "Releases" describes.

  pending            exit 0 and print the number of Unreleased entries users can notice, exit 1 if there are none
  version            print __version__ from src/gtop/__init__.py
  prepare --bump B   bump __version__ (B = patch, minor or major) and move both Unreleased sections of
                     CHANGELOG.md under the new version; print the new version
  notes VERSION      print bilingual release notes built from that version's CHANGELOG sections

Entries marked `内部：` / `Internal:` stay in the CHANGELOG but do not count as pending and are left out of
the notes. It only edits text files. It never builds, tags or publishes anything.
"""
import argparse
import datetime
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = "src/gtop/__init__.py"
VERSION_LINE = re.compile(r'^__version__ = "(\d+\.\d+\.\d+)"$', re.M)
ZH_HEAD, EN_HEAD = "### 未发布", "### Unreleased"
UPGRADE_HEADS = ("#### 升级注意", "#### Upgrade notes")
INTERNAL = re.compile(r"- (内部|Internal)\s*[：:]")
REPO = "cliecy/gtop-tui"


def read(root, rel):
    return (root / rel).read_text(encoding="utf-8")


def write(root, rel, text):
    (root / rel).write_text(text, encoding="utf-8")


def parse_version(text):
    m = VERSION_LINE.search(text)
    if not m:
        raise SystemExit(f'No __version__ = "X.Y.Z" line in {VERSION_FILE}')
    return m.group(1)


def next_version(version, bump):
    major, minor, patch = (int(x) for x in version.split("."))
    if bump == "patch":
        return f"{major}.{minor}.{patch + 1}"
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    if bump == "major":
        return f"{major + 1}.0.0"
    raise SystemExit(f"Unknown bump {bump!r}: use patch, minor or major.")


def drop_empty_headings(body):
    """Remove template headings (#### ...) that have nothing under them."""
    parts = re.split(r"^(?=#{4,} )", body, flags=re.M)
    return "".join(p for p in parts if not p.startswith("####") or p.partition("\n")[2].strip()).strip()


def drop_internal(body):
    """Remove the internal entries, with their continuation lines."""
    kept, skipping = [], False
    for line in body.splitlines():
        if INTERNAL.match(line):
            skipping = True
        elif not line.startswith((" ", "\t")):
            skipping = False
        if not skipping:
            kept.append(line)
    return drop_empty_headings("\n".join(kept))


def section(changelog, head):
    """Return (start, end) of the body of the section whose heading matches the regex `head`."""
    heads = list(re.finditer(rf"^{head}[^\n]*\n", changelog, re.M))
    if len(heads) != 1:
        raise SystemExit(f"Expected one CHANGELOG heading matching {head!r}, found {len(heads)}")
    start = heads[0].end()
    # The link definitions at the end of the file are not part of the last section.
    m = re.compile(r"^(#{2,3} |\[[^\]\n]+\]: )", re.M).search(changelog, start)
    return start, (m.start() if m else len(changelog))


def unreleased(changelog):
    """Chinese and English Unreleased entries."""
    out = []
    for head in (ZH_HEAD, EN_HEAD):
        a, b = section(changelog, re.escape(head) + "$")
        out.append(drop_empty_headings(changelog[a:b]))
    return out


def version_section(changelog, version):
    """Chinese and English bodies of `### [X.Y.Z] - DATE`."""
    parts = re.split(r"^(?=## English$)", changelog, flags=re.M)
    if len(parts) != 2:
        raise SystemExit("CHANGELOG.md needs one `## English` heading, after the Chinese part.")
    bodies = []
    for part in parts:
        a, b = section(part, r"### \[%s\]" % re.escape(version))
        bodies.append(part[a:b].strip())
    return bodies


def entries(body):
    return [line for line in body.splitlines() if line.startswith("- ")]


def pending(root=ROOT):
    return sum(len(entries(drop_internal(body))) for body in unreleased(read(root, "CHANGELOG.md")))


def prepare(root, bump, date=None):
    source = read(root, VERSION_FILE)
    old = parse_version(source)
    new = next_version(old, bump)
    date = date or datetime.date.today().isoformat()

    changelog = read(root, "CHANGELOG.md")
    zh, en = unreleased(changelog)
    if not entries(drop_internal(zh)) or not entries(drop_internal(en)):
        raise SystemExit("Both Unreleased sections need an entry users can notice before a release.")
    for head, body in ((ZH_HEAD, zh), (EN_HEAD, en)):
        a, b = section(changelog, re.escape(head) + "$")
        changelog = changelog[:a] + f"\n### [{new}] - {date}\n\n{body}\n\n" + changelog[b:]
    link = f"[{new}]: https://github.com/{REPO}/releases/tag/v{new}\n"
    m = re.search(r"^\[\d+\.\d+\.\d+\]: ", changelog, re.M)
    at = m.start() if m else len(changelog)
    write(root, "CHANGELOG.md", changelog[:at] + link + changelog[at:])
    write(root, VERSION_FILE, VERSION_LINE.sub(f'__version__ = "{new}"', source, count=1))
    return new


def notes(root, version):
    zh, en = version_section(read(root, "CHANGELOG.md"), version)
    source = f"git+https://github.com/{REPO}@v{version}"
    texts = (
        ("## 中文", "### 升级注意", f"- 升级：`uv tool install --force {source}`，或 `pipx install --force {source}`。",
         "- 无需其他操作，现有设置会保留。"),
        ("## English", "### Upgrade notes",
         f"- To upgrade: `uv tool install --force {source}`, or `pipx install --force {source}`.",
         "- Nothing else to do. Your settings are kept."),
    )
    out = []
    for body, upgrade_head, (title, heading, how, nothing_else) in zip((zh, en), UPGRADE_HEADS, texts):
        changes, _, rest = drop_internal(body).partition(upgrade_head + "\n")
        # Other #### headings after the upgrade notes belong to the changes.
        extra, sep, more = rest.partition("\n#### ")
        changes = (changes.strip() + (f"\n\n#### {more}" if sep else "")).strip()
        if not entries(changes):
            raise SystemExit(f"{version} has no user-visible entry under {title} in CHANGELOG.md")
        out.append(f"{title}\n{changes}\n\n{heading}\n{how}\n{extra.strip() or nothing_else}\n")
    return "\n".join(out) + f"\n安装 / Install: `uv tool install {source}`\n"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--root", type=Path, default=ROOT)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pending")
    sub.add_parser("version")
    pp = sub.add_parser("prepare")
    pp.add_argument("--bump", choices=["patch", "minor", "major"], default="patch")
    pn = sub.add_parser("notes")
    pn.add_argument("version")
    args = p.parse_args(argv)

    if args.cmd == "pending":
        n = pending(args.root)
        print(n)
        return 0 if n else 1
    if args.cmd == "version":
        print(parse_version(read(args.root, VERSION_FILE)))
    elif args.cmd == "prepare":
        print(prepare(args.root, args.bump))
    elif args.cmd == "notes":
        sys.stdout.write(notes(args.root, args.version.lstrip("v")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
