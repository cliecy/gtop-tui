# Maintaining gtop-tui

Rules for agents that maintain this repository. [README.md](README.md) (Chinese) describes the features, key bindings and install commands. [CHANGELOG.md](CHANGELOG.md) records every user-visible change.

The owner's standing instructions are:

- Read everything people raise in issues and PRs. Merge what should be merged, ask the owner about anything uncertain, and reply where a reply is due.
- Release a small version as soon as merged changes are worth one. Don't hold changes back for a long time.
- Always write the changes up properly when releasing.

## Never do these

- Never rewrite the history of `master` or force-push it. Never force-push a branch someone else owns. Never create, move or delete a tag or a release by hand; the [Release workflow](.github/workflows/release.yml) does that.
- Never change [LICENSE](LICENSE).
- Never delete, rename, transfer or archive the repository, and never change whether it is public or private.
- Never connect to real hosts. `gtop-tui` (the TUI), `gtop-tui probe <alias>` and `scripts/screenshot.py <alias>` open SSH connections to machines in the local `~/.ssh/config`. These are the owner's shared GPU servers and Slurm clusters, and the live drill-down can run `srun --jobid=<job> --overlap` inside their jobs. Leave real-host checks to the owner, and say in the PR that they were not run.
- Never paste output from the owner's environment into issues, PRs, commits or fixtures. `gtop-tui hosts` prints host aliases, user names and addresses from `~/.ssh/config`. Fixtures under `tests/data/` must be sanitized (no real host names, user names, job names or IP addresses).
- Never touch the owner's installed copy or settings. Don't run `uv tool install`, `uv tool upgrade` or `uv tool uninstall` for gtop-tui, and don't read or write `~/.config/gtop-tui/settings.json`. Use `uv run` in the repository, or `uvx --isolated` (see [After the release](#after-the-release)), instead.
- Never change the shared fixtures in `tests/data/` or their expected results just to make a test pass. They are the behaviour contract shared with the macOS app (see [Relationship with gtop-gui](#relationship-with-gtop-gui)).
- Never commit `uv.lock`, `.venv/`, `dist/` or other build output. `.gitignore` already excludes them.

## Project layout

A Python (>= 3.11) Textual TUI, packaged with hatchling and managed with [uv](https://docs.astral.sh/uv/). The only runtime dependency is `textual`. The console script `gtop-tui` maps to `gtop.app:main`.

| Path | Contents |
|---|---|
| `src/gtop/__init__.py` | `__version__`, the single source of the version |
| `src/gtop/app.py` | Textual app, views, key bindings, CLI (`--version`, `probe`, `hosts`) |
| `src/gtop/store.py` | asyncio monitor store: polling, history, live drill-down scheduling |
| `src/gtop/ssh_client.py` | runs the system `ssh` (looked up on `PATH`) with ControlMaster; probe scripts |
| `src/gtop/ssh_config.py` | `~/.ssh/config` parser (`Include`, globs, `# @group:` remarks) |
| `src/gtop/nvidia_smi.py`, `src/gtop/slurm.py` | output parsers for `nvidia-smi` and `scontrol`/`sinfo`/`squeue` |
| `src/gtop/filters.py`, `src/gtop/models.py`, `src/gtop/render.py`, `src/gtop/settings_store.py` | filter rules, data models, cell rendering, settings JSON |
| `tests/` | pytest suite; `tests/data/` holds the shared raw-output fixtures |
| `scripts/screenshot.py` | headless smoke test against **real** hosts (owner only, see above) |
| `scripts/prepare_release.py` | prepares the release PR and writes the release notes |
| `scripts/release_check.py`, `scripts/update_formula.py` | used by the Release workflow: what to release, and the Homebrew formula update |
| `scripts/pr_gate.py`, `scripts/pr_report.py` | the rules and the comment of Merge checks |
| `.github/workflows/` | `ci.yml` (CI), `release.yml` (Release), `pr-review.yml` (Merge checks) |
| `.github/MAINTAINERS` | GitHub logins whose PRs are not external |

## Build, test and lint

Run these from the repository root. `uv` creates `.venv/` and resolves dependencies on first use. All of these work offline once the cache is warm and never contact an SSH host.

```sh
uv sync                                       # create .venv with runtime + dev deps (pytest)
uv run pytest -q                              # full test suite (a few seconds)
uv run --isolated --python 3.11 pytest -q     # same, on the oldest supported Python
uv run --isolated --python 3.14 pytest -q     # same, on the newest Python CI uses
uv run gtop-tui --version                     # prints "gtop-tui <version>"; safe, no SSH
uv build -o "$(mktemp -d)"                    # build sdist + wheel; check the file names carry the new version
```

`uv run --python X` downloads that Python if it isn't installed. `tests/test_app.py` drives the TUI headlessly with Textual's `run_test` and fake data, so it is safe to run.

CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs `uv run pytest -q` and `uv build` on ubuntu-latest with Python 3.11 and 3.14, on every push to `master` and on every pull request. Its **Tests passed** job is the one to require in branch protection. A push to `master` never cancels the CI run of an earlier push, because a release needs CI on its own commit. There is no lint or type-check step in CI. Every PR needs `uv run pytest -q` to pass locally and CI to be green.

Lint is not configured and not enforced. `uvx ruff check .` currently reports about 160 findings with ruff's default rules, mostly style (`Optional[X]` annotations, quoted annotations, broad `except`) plus a few unused imports and variables. The `F821` hits in `src/gtop/store.py` are forward references in string annotations, not runtime errors. Don't mix lint cleanups into feature or fix PRs. If you want to clean them up, do it in its own PR, and ask the owner before adding ruff to `pyproject.toml` or CI.

## Relationship with gtop-gui

This is the terminal version of the macOS app [cliecy/gtop-gui](https://github.com/cliecy/gtop-gui). The parsers, filter rules and scheduling logic are a 1:1 port of its Swift `GTopCore`, and both sides test against the same fixtures (`tests/data/` here, `Tests/GTopCoreTests` there).

- When you change parsing or decision logic, add or update a fixture-backed test here.
- If the Swift side needs the same change, add a bullet to the README section **待同步到 Swift 端的行为修正** (behaviour fixes pending on the Swift side), in Chinese like the existing ones, naming the Python function, the Swift file and the regression fixture. Don't open PRs on gtop-gui without asking the owner.

## Releases

### Version and semver

- The version lives in one place: `__version__` in [src/gtop/__init__.py](src/gtop/__init__.py). `pyproject.toml` reads it through `[tool.hatch.version]`, and the TUI header and `gtop-tui --version` show it. Don't add a version anywhere else.
- Bug fixes get a patch release (`0.2.1` → `0.2.2`). New user-facing features get a minor release (`0.2.x` → `0.3.0`). Changes that break existing settings in `settings.json`, remove a command or key binding, or raise `requires-python` need the owner's decision first.
- Tags are `vX.Y.Z`, annotated, on a commit on `master`. The Release workflow creates them. `v0.1.0` was never tagged.

### When to release

Release a small version as soon as merged changes are worth one: a fix users will notice, or a new feature. Don't batch them for weeks. CI on `master` must be green. Pure refactors, tests, CI or docs changes don't need a release on their own.

### How to release

Merging the release PR is the only step. GitHub Actions does the rest; nobody tags or edits notes by hand.

1. Check that there is something to release: `python3 scripts/prepare_release.py pending` prints the number of `Unreleased` entries users can notice, and exits 1 if there are none.
2. Open the release PR from a branch named `release/vX.Y.Z` in this repository, titled `Release X.Y.Z`:
   ```sh
   git fetch origin && git switch --no-track -c release/vX.Y.Z origin/master
   python3 scripts/prepare_release.py prepare --bump patch   # or minor or major; prints the new version
   python3 scripts/prepare_release.py notes X.Y.Z            # read what will be published
   uv run pytest -q
   ```
   `prepare` bumps `__version__` and moves both `Unreleased` sections under the new version. The PR changes only `src/gtop/__init__.py` and `CHANGELOG.md`. Fix wording in the CHANGELOG, because the notes are built from it.
3. Merge it once CI and Merge checks are green.

When CI passes on `master` for the commit that introduced the version, the [Release workflow](.github/workflows/release.yml) builds the wheel and sdist from that commit, installs the wheel in a clean environment and checks `gtop-tui --version`. It then creates a draft release with both files, downloads them again and compares, pushes the tag and publishes the release as Latest. PRs merged after the release PR wait for the next release. The package is not published to PyPI.

Last, it opens a PR in [cliecy/homebrew-tap](https://github.com/cliecy/homebrew-tap) that points `Formula/gtop-tui.rb` at the new tag. The PR says whether the Python requirements changed, in which case the formula's `resource` blocks need updating before it is merged. This needs the `TAP_TOKEN` secret. Without a working token the release still succeeds, and the run shows a warning with the SHA-256 for updating the formula by hand.

### If a release fails

- Nothing is public until the last steps. The workflow asks whether a **published** release exists, so every later passing CI run on `master` retries by itself. To retry at once, run `gh workflow run release.yml` (Actions → Release → Run workflow). A draft left by a failed run is replaced.
- The package is built from the release commit, but the scripts and the CHANGELOG come from the latest `master`, so fixes to them apply to the retry. If the package itself is broken, fix it and release the next version.
- If the workflow says CI for the release commit failed, re-run that CI run. If it says the tag points at another commit, ask the owner.
- Don't merge the next release PR before the current version is published. Only the current version on `master` is released.
- If only the Homebrew PR is missing, fix the token and re-run the `homebrew` job of that Release run.

To test the pipeline without releasing, run `gh workflow run release.yml -f dry_run=true`. It does everything up to the draft, for the current version even if it is already released, and keeps the package and the notes in the run's `release` artifact.

The `release` environment holds `TAP_TOKEN` and may be used only from `master`.

### After the release

- `gh release view vX.Y.Z` shows the notes and both files, and `gh release list` marks it **Latest**.
- The tag installs and reports the right version, in a throwaway environment that doesn't touch the owner's installed copy:
  ```sh
  uvx --isolated --from git+https://github.com/cliecy/gtop-tui@vX.Y.Z gtop-tui --version
  ```

### Release notes

`scripts/prepare_release.py notes` writes them from the CHANGELOG: a `## 中文` section, a `## English` section with the same content, each with upgrade notes, and the install line. What you control is the CHANGELOG text:

- One bullet for each change a user can notice, saying what changed for them, not how the code changed. Prefix fixes with `修复：` / `Fix:`.
- The upgrade notes always say how to upgrade. If users must know more, such as settings that changed or reset, new requirements on the remote hosts (`nvidia-smi`, Slurm versions), or a higher minimum Python, add it as bullets under `#### 升级注意` / `#### Upgrade notes` at the end of the two `Unreleased` sections. Otherwise the notes say that nothing else is needed and settings are kept.

### CHANGELOG

[CHANGELOG.md](CHANGELOG.md) has a Chinese and an English part, matching the release notes. Each starts with an `Unreleased` section (`未发布` in the Chinese part). Every merged PR adds one line to both `Unreleased` sections, in the PR itself or right after merging. Changes users won't notice (tests, refactors, CI) get an `Internal:` / `内部：` prefix and are left out of the release notes. `prepare_release.py prepare` turns the `Unreleased` sections into the version sections; it refuses when they hold nothing users can notice.

## Issues and pull requests

Check open items at the start of every maintenance pass:

```sh
gh issue list --state open
gh pr list --state open
gh pr checks <number>
```

Read every new issue, PR and comment. Reply in the language the person wrote in (most likely Chinese or English).

Triage:

- **Merge** an external PR that meets the bar below. Squash-merge it (`gh pr merge <number> --squash`) and add its CHANGELOG line if the author didn't.
- **Ask the owner** about feature requests that change defaults or scope, anything involving security (for example how SSH commands are built or what runs on remote hosts), licensing or the release process, changes that would make gtop-tui and gtop-gui behave differently, and anything you are not sure about. Ask through the coordinator, or on the issue, and wait before acting.
- **Reply** to questions, duplicates (link the original) and reports that need more information. Ask for the gtop-tui version (`gtop-tui --version`), the OS, the Python version, and sanitized command output such as `nvidia-smi` or `scontrol show node` with host and user names removed. Don't ask for full SSH configs or private keys.
- To fix a reported parsing bug, turn the sanitized output into a fixture under `tests/data/` with a test, then fix the parser.
- Close an issue only when the fix is released or the reporter confirms it is resolved.

An external PR can be merged when all of these hold:

- CI is green.
- The change is clear, focused and within the project's scope: a terminal monitor for GPUs and Slurm over SSH, kept in line with gtop-gui.
- It doesn't touch LICENSE, `.github/`, the version in `src/gtop/__init__.py` or the review and release scripts.
- It doesn't bundle unrelated changes, generated files, `uv.lock` or local settings, and it contains no real host names, user names or addresses.
- Parser changes come with fixture-backed tests. User-visible changes come with CHANGELOG lines and README updates (key bindings, commands).

If a PR meets everything except a small fix, ask the author to make it. Don't push to their branch without asking.

The [PR checks workflow](.github/workflows/pr-review.yml) runs `scripts/pr_gate.py` on every PR: the rules above that can be read from file names and changed lines. The rules and scripts come from `master`, never from the PR. Its **Merge checks** job fails unless the result is `ready-to-merge`, and it sets one label and one comment (fork PRs get a read-only token, so they may have neither, but the job result still counts):

- `ready-to-merge`: no rule stops it. CI and a review of the code still have to pass.
- `needs-changes`: something small to fix, such as missing CHANGELOG lines or generated files.
- `needs-owner`: it touches LICENSE, `.github/`, the review and release scripts or the version. This also applies to maintainers' PRs.
- `blocked`: an external PR changes `__version__`, which would publish a release.

Two labels that only people with triage access can set adjust it, and adding or removing either re-runs the job. `owner-approved` accepts a `needs-owner` result and is removed when new commits arrive. Only the owner decides that; agents don't add it on their own. `no-changelog` skips the CHANGELOG rule for changes users cannot notice. Release PRs from `release/vX.Y.Z` in this repository are recognised and may only change the version and the CHANGELOG.
