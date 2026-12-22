#!/usr/bin/env python3
"""Decide whether the Release workflow has something to release, and from which commit.

  release_check.py --repo OWNER/NAME --ref origin/master [--manual] [--dry-run]

Reads git, the remote tags, the GitHub releases and the CI runs; changes nothing. When there is something to
release (or to dry-run) it writes release=true, sha, version, tag and tag_exists to $GITHUB_OUTPUT. It exits 1
when a person has to act.
"""
import argparse
import json
import os
import subprocess
import sys

import prepare_release


def run(*cmd):
    return subprocess.run(cmd, check=True, stdout=subprocess.PIPE, text=True).stdout


def find_release_commit(ref, cwd="."):
    """(sha, version): the commit on the default branch that introduced the version it has now."""
    git = ("git", "-C", str(cwd))
    path = prepare_release.VERSION_FILE
    found = current = None
    # First parents only: for a merged PR that is the merge commit, the one CI tested on the branch.
    for sha in run(*git, "log", "--first-parent", "--format=%H", ref, "--", path).split():
        version = prepare_release.parse_version(run(*git, "show", f"{sha}:{path}"))
        if current not in (None, version):
            break
        found, current = sha, version
    if not found:
        raise SystemExit(f"No commit on {ref} changes {path}")
    return found, current


def tag_commit(ls_remote, tag):
    """The commit a tag points at, from `git ls-remote` output, or None. Annotated tags are peeled."""
    refs = {ref: sha for sha, ref in (line.split("\t") for line in ls_remote.splitlines())}
    return refs.get(f"refs/tags/{tag}^{{}}") or refs.get(f"refs/tags/{tag}")


def decide(sha, tag, published, tagged, ci, manual=False, dry_run=False):
    """Return (action, message); action is release, skip (nothing to do now) or fail.

    published: a published release exists for the tag. tagged: the commit the tag points at, or None.
    ci: the latest CI run of the release commit ({"status", "conclusion"}), or None.
    """
    if not dry_run:
        if published:
            return "skip", f"{tag} is already published. Nothing to release."
        if tagged and tagged != sha:
            return "fail", (f"Tag {tag} exists without a published release and points at {tagged}, not at the "
                            f"release commit {sha}. The owner has to sort this out.")
    if not ci:
        if manual or dry_run:
            return "fail", f"No CI run for the release commit {sha}."
        return "skip", f"CI for the release commit {sha} has not started; its completion releases {tag}."
    if ci["status"] != "completed":
        message = f"CI for the release commit {sha} has not finished"
        if dry_run:
            return "fail", f"{message}. Start the dry run again when it has."
        return "skip", f"{message}; its completion releases {tag}."
    if ci["conclusion"] != "success":
        return "fail", (f"CI for the release commit {sha} concluded {ci['conclusion']}. Re-run it, or fix the "
                        "problem and release the next version.")
    return "release", f"{'Dry run of' if dry_run else 'Releasing'} {tag} from {sha}."


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--repo", required=True)
    p.add_argument("--ref", required=True)
    p.add_argument("--manual", action="store_true", help="started by hand, not by a finished CI run")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)

    sha, version = find_release_commit(args.ref)
    tag = f"v{version}"
    releases = json.loads(run("gh", "release", "list", "-R", args.repo, "--exclude-drafts", "--limit", "1000",
                              "--json", "tagName"))
    published = any(r["tagName"] == tag for r in releases)
    tagged = tag_commit(run("git", "ls-remote", "origin", f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"), tag)
    runs = json.loads(run("gh", "run", "list", "-R", args.repo, "--workflow", "ci.yml", "--commit", sha,
                          "--event", "push", "--limit", "1", "--json", "status,conclusion"))
    action, message = decide(sha, tag, published, tagged, runs[0] if runs else None, args.manual, args.dry_run)
    print({"fail": "::error::", "skip": "::notice::", "release": ""}[action] + message)
    if action == "release":
        prepare_release.notes(prepare_release.ROOT, version)  # fail now if the CHANGELOG has no such section
        outputs = {"release": "true", "sha": sha, "version": version, "tag": tag,
                   "tag_exists": "true" if tagged else "false"}
        with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a", encoding="utf-8") as out:
            out.writelines(f"{k}={v}\n" for k, v in outputs.items())
    return 1 if action == "fail" else 0


if __name__ == "__main__":
    sys.exit(main())
