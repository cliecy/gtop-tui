"""The PR gate and the release scripts follow AGENTS.md."""
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "scripts"))
import pr_gate  # noqa: E402
import pr_report  # noqa: E402
import prepare_release  # noqa: E402
import release_check  # noqa: E402
import update_formula  # noqa: E402

# --- prepare_release.py

CHANGELOG = """# Changelog

说明「未发布」 / Unreleased.

## 中文

### 未发布
{zh}
### [0.2.1] - 2026-12-17

- 修复：旧问题。

## English

### Unreleased
{en}
### [0.2.1] - 2026-12-17

- Fix: an old thing.

[0.2.1]: https://github.com/cliecy/gtop-tui/releases/tag/v0.2.1
"""
ZH = "\n- 修复：一个问题，\n  第二行。\n- 内部：重构，\n  细节。\n\n#### 新增\n"
EN = "\n- Fix: a thing,\n  second line.\n- Internal: refactor,\n  details.\n\n#### Added\n"


@pytest.fixture
def repo(tmp_path):
    def make(zh=ZH, en=EN):
        (tmp_path / "src/gtop").mkdir(parents=True, exist_ok=True)
        (tmp_path / prepare_release.VERSION_FILE).write_text('"""Doc."""\n\n__version__ = "0.2.1"\n', encoding="utf-8")
        (tmp_path / "CHANGELOG.md").write_text(CHANGELOG.format(zh=zh, en=en), encoding="utf-8")
        return tmp_path
    return make


def test_next_version():
    assert prepare_release.next_version("1.3.2", "patch") == "1.3.3"
    assert prepare_release.next_version("1.3.2", "minor") == "1.4.0"
    assert prepare_release.next_version("1.3.2", "major") == "2.0.0"


def test_prepare_moves_entries_and_bumps(repo):
    root = repo()
    assert prepare_release.pending(root) == 2
    assert prepare_release.prepare(root, "patch", "2026-12-22") == "0.2.2"
    assert (root / prepare_release.VERSION_FILE).read_text(encoding="utf-8") == '"""Doc."""\n\n__version__ = "0.2.2"\n'
    text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "### 未发布\n\n### [0.2.2] - 2026-12-22\n\n- 修复：一个问题，\n  第二行。\n- 内部：重构，\n  细节。\n\n### [0.2.1]" in text
    assert "### Unreleased\n\n### [0.2.2] - 2026-12-22\n\n- Fix: a thing,\n" in text
    assert "/v0.2.2\n[0.2.1]: " in text
    assert "####" not in text
    assert prepare_release.unreleased(text) == ["", ""]
    assert prepare_release.pending(root) == 0


@pytest.mark.parametrize("zh, en", [
    ("\n", "\n"),
    ("\n#### 新增\n\n", "\n#### Added\n\n"),
    ("\n- 内部：重构。\n\n", "\n- Internal: refactor.\n\n"),
    ("\n- 修复：问题。\n\n", "\n"),
])
def test_prepare_refuses_without_visible_entries(repo, zh, en):
    root = repo(zh, en)
    before = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    with pytest.raises(SystemExit):
        prepare_release.prepare(root, "patch")
    assert (root / "CHANGELOG.md").read_text(encoding="utf-8") == before


def test_notes(repo):
    root = repo()
    prepare_release.prepare(root, "patch")
    assert prepare_release.notes(root, "0.2.2") == """## 中文
- 修复：一个问题，
  第二行。

### 升级注意
- 升级：`uv tool install --force git+https://github.com/cliecy/gtop-tui@v0.2.2`，或 `pipx install --force git+https://github.com/cliecy/gtop-tui@v0.2.2`。
- 无需其他操作，现有设置会保留。

## English
- Fix: a thing,
  second line.

### Upgrade notes
- To upgrade: `uv tool install --force git+https://github.com/cliecy/gtop-tui@v0.2.2`, or `pipx install --force git+https://github.com/cliecy/gtop-tui@v0.2.2`.
- Nothing else to do. Your settings are kept.

安装 / Install: `uv tool install git+https://github.com/cliecy/gtop-tui@v0.2.2`
"""


def test_notes_use_upgrade_notes_from_changelog(repo):
    root = repo("\n- 新增：视图。\n\n#### 升级注意\n\n- 需要 Python 3.12。\n\n",
                "\n- New view.\n\n#### Upgrade notes\n\n- Needs Python 3.12.\n\n")
    prepare_release.prepare(root, "minor")
    text = prepare_release.notes(root, "0.3.0")
    assert "v0.3.0`。\n- 需要 Python 3.12。\n\n## English" in text
    assert "v0.3.0`.\n- Needs Python 3.12.\n\n安装" in text
    assert "Nothing else to do" not in text


def test_notes_need_the_version_in_the_changelog(repo):
    with pytest.raises(SystemExit):
        prepare_release.notes(repo(), "9.9.9")


def test_current_version_has_notes():
    # Runs on the release PR too, so a version bump without its CHANGELOG sections fails there.
    version = prepare_release.parse_version(prepare_release.read(PROJECT, prepare_release.VERSION_FILE))
    assert f"@v{version}`" in prepare_release.notes(PROJECT, version)
    prepare_release.pending(PROJECT)


# --- release_check.py

SHA, OTHER = "a" * 40, "b" * 40
PASSED = {"status": "completed", "conclusion": "success"}
FAILED = {"status": "completed", "conclusion": "failure"}
RUNNING = {"status": "in_progress", "conclusion": ""}


@pytest.mark.parametrize("published, tagged, ci, options, action", [
    (False, None, PASSED, {}, "release"),
    (True, SHA, PASSED, {}, "skip"),
    (True, SHA, FAILED, {}, "skip"),
    (False, SHA, PASSED, {}, "release"),  # resume a release that failed after tagging
    (False, OTHER, PASSED, {}, "fail"),
    (False, None, RUNNING, {}, "skip"),
    (False, None, RUNNING, {"manual": True}, "skip"),
    (False, None, None, {}, "skip"),
    (False, None, None, {"manual": True}, "fail"),
    (False, None, FAILED, {}, "fail"),
    (False, None, {"status": "completed", "conclusion": "cancelled"}, {}, "fail"),
    (True, SHA, PASSED, {"manual": True, "dry_run": True}, "release"),
    (False, OTHER, PASSED, {"manual": True, "dry_run": True}, "release"),
    (True, SHA, RUNNING, {"manual": True, "dry_run": True}, "fail"),
    (True, SHA, FAILED, {"manual": True, "dry_run": True}, "fail"),
])
def test_release_decision(published, tagged, ci, options, action):
    assert release_check.decide(SHA, "v1.0.0", published, tagged, ci, **options)[0] == action


def test_tag_commit_peels_annotated_tags():
    annotated = f"{OTHER}\trefs/tags/v1.0.0\n{SHA}\trefs/tags/v1.0.0^{{}}\n"
    assert release_check.tag_commit(annotated, "v1.0.0") == SHA
    assert release_check.tag_commit(f"{OTHER}\trefs/tags/v1.0.0\n", "v1.0.0") == OTHER
    assert release_check.tag_commit("", "v1.0.0") is None


def test_release_commit_introduced_the_version(tmp_path):
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(version, doc="", other=""):
        file = tmp_path / prepare_release.VERSION_FILE
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f'"""{doc}"""\n__version__ = "{version}"\n', encoding="utf-8")
        (tmp_path / "other").write_text(other, encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", version)
        return git("rev-parse", "HEAD")

    git("init", "-q", "-b", "master")
    commit("0.1.0")
    release = commit("0.2.0")
    commit("0.2.0", other="a later PR")
    commit("0.2.0", doc="same version, other change to the file", other="a later PR")
    assert release_check.find_release_commit("master", tmp_path) == (release, "0.2.0")
    # A merge commit counts, not the commit on the merged branch.
    git("switch", "-qc", "release/v0.2.1")
    commit("0.2.1")
    git("switch", "-q", "master")
    git("merge", "-q", "--no-ff", "-m", "merge", "release/v0.2.1")
    assert release_check.find_release_commit("master", tmp_path) == (git("rev-parse", "HEAD"), "0.2.1")


# --- update_formula.py

FORMULA = """class GtopTui < Formula
  url "https://github.com/cliecy/gtop-tui/archive/refs/tags/v0.2.1.tar.gz"
  sha256 "{old}"

  resource "rich" do
    url "https://files.pythonhosted.org/packages/rich-15.0.0.tar.gz"
    sha256 "{old}"
  end
end
"""


def test_formula_update_leaves_resources_alone():
    old, text = update_formula.update(FORMULA.format(old="0" * 64), "0.3.0", "f" * 64)
    assert old == "0.2.1"
    assert text.count("f" * 64) == 1 and text.count("0" * 64) == 1
    assert "refs/tags/v0.3.0.tar.gz" in text and "v0.2.1" not in text
    with pytest.raises(SystemExit):
        update_formula.update("class GtopTui < Formula\nend\n", "0.3.0", "f" * 64)


def test_formula_pr_says_when_requirements_changed():
    def requirements(*deps):
        return update_formula.requirements(f"[project]\nrequires-python = '>=3.11'\ndependencies = {list(deps)}\n")
    same = update_formula.body("0.2.1", "0.3.0", "f" * 64, requirements("textual>=1.0"), requirements("textual>=1.0"))
    assert "unchanged" in same
    changed = update_formula.body("0.2.1", "0.3.0", "f" * 64, requirements("textual>=1.0"), requirements("textual>=9"))
    assert "does not update the `resource` blocks" in changed and "textual>=9" in changed


# --- pr_gate.py and pr_report.py

def f(name, patch="@@"):
    return {"filename": name, "status": "modified", "patch": patch}


BOTH = f("CHANGELOG.md", "@@ -7,2 +7,3 @@\n+- 修复：视图。\n@@ -78 +79,2 @@\n+- Fix: the view.\n")
BUMP = f("src/gtop/__init__.py", '@@ -8 +8 @@\n-__version__ = "0.2.1"\n+__version__ = "0.2.2"')


def gate(files, external=True, **options):
    return pr_gate.check(files, external, **options)["verdict"]


def test_gate_changelog_rule():
    code = f("src/gtop/app.py")
    assert gate([f("docs.md"), f("tests/test_app.py")]) == "ready"
    assert gate([code]) == "changes"
    assert gate([code, f("CHANGELOG.md", "+- Fix: the view.\n")]) == "changes"
    assert gate([code, f("CHANGELOG.md", "+- 修复：视图。\n")]) == "changes"
    assert gate([code, BOTH]) == "ready"
    assert gate([code], no_changelog=True) == "ready"
    assert gate([code, f("LICENSE")], no_changelog=True) == "owner"


@pytest.mark.parametrize("name", ["LICENSE", ".github/workflows/ci.yml", ".github/MAINTAINERS", *pr_gate.PROTECTED[2:]])
@pytest.mark.parametrize("external", [True, False])
def test_gate_protected_files_need_the_owner(name, external):
    assert gate([f(name)], external) == "owner"


def test_gate_protects_every_release_script():
    used = {p.name for p in (PROJECT / "scripts").glob("*.py")} - {"screenshot.py"}
    assert {f"scripts/{name}" for name in used} <= set(pr_gate.PROTECTED)


def test_gate_version_and_junk():
    assert gate([BUMP, BOTH], external=True) == "blocked"
    assert gate([BUMP, BOTH], external=False) == "owner"
    assert gate([f("src/gtop/__init__.py", "+# comment"), BOTH]) == "ready"
    assert gate([{"filename": "src/gtop/__init__.py"}, BOTH]) == "blocked"
    assert gate([f("uv.lock")]) == "changes"


def test_gate_release_pr():
    assert gate([BUMP, BOTH], external=False, release="0.2.2") == "ready"
    assert gate([BUMP, BOTH], external=False, release="0.3.0") == "changes"
    assert gate([BUMP], external=False, release="0.2.2") == "changes"
    assert gate([BUMP, BOTH, f("src/gtop/app.py")], external=False, release="0.2.2") == "owner"


def test_report():
    assert pr_report.final_verdict({"verdict": "owner"}) == "owner"
    assert pr_report.final_verdict({"verdict": "owner"}, owner_approved=True) == "ready"
    for verdict in ("changes", "blocked"):
        assert pr_report.final_verdict({"verdict": verdict}, owner_approved=True) == verdict
    text = pr_report.body("changes", ["Add a CHANGELOG line."])
    assert text.startswith(pr_report.MARKER) and "- Add a CHANGELOG line." in text
