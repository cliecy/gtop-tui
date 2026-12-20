# Maintaining gtop-tui

Rules for agents that maintain this repository. [README.md](README.md) (Chinese) describes the features, key bindings and install commands. [CHANGELOG.md](CHANGELOG.md) records every user-visible change.

The owner's standing instructions are:

- Read everything people raise in issues and PRs. Merge what should be merged, ask the owner about anything uncertain, and reply where a reply is due.
- Release a small version as soon as merged changes are worth one. Don't hold changes back for a long time.
- Always write the changes up properly when releasing.

## Never do these

- Never rewrite the history of `master` or force-push it. Never force-push a branch someone else owns. Never move or delete a published tag.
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
| `.github/workflows/ci.yml` | the only workflow |

## Build, test and lint

Run these from the repository root. `uv` creates `.venv/` and resolves dependencies on first use. All of these work offline once the cache is warm and never contact an SSH host.

```sh
uv sync                                       # create .venv with runtime + dev deps (pytest)
uv run pytest -q                              # full test suite (24 tests, a few seconds)
uv run --isolated --python 3.11 pytest -q     # same, on the oldest supported Python
uv run --isolated --python 3.14 pytest -q     # same, on the newest Python CI uses
uv run gtop-tui --version                     # prints "gtop-tui <version>"; safe, no SSH
uv build -o "$(mktemp -d)"                    # build sdist + wheel; check the file names carry the new version
```

`uv run --python X` downloads that Python if it isn't installed. `tests/test_app.py` drives the TUI headlessly with Textual's `run_test` and fake data, so it is safe to run.

CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs `uv run pytest -q` on ubuntu-latest with Python 3.11 and 3.14, on every push to `master` and on every pull request. There is no lint, type-check or build step in CI. Every PR needs `uv run pytest -q` to pass locally and CI to be green.

Lint is not configured and not enforced. `uvx ruff check .` currently reports about 160 findings with ruff's default rules, mostly style (`Optional[X]` annotations, quoted annotations, broad `except`) plus a few unused imports and variables. The `F821` hits in `src/gtop/store.py` are forward references in string annotations, not runtime errors. Don't mix lint cleanups into feature or fix PRs. If you want to clean them up, do it in its own PR, and ask the owner before adding ruff to `pyproject.toml` or CI.

## Relationship with gtop-gui

This is the terminal version of the macOS app [cliecy/gtop-gui](https://github.com/cliecy/gtop-gui). The parsers, filter rules and scheduling logic are a 1:1 port of its Swift `GTopCore`, and both sides test against the same fixtures (`tests/data/` here, `Tests/GTopCoreTests` there).

- When you change parsing or decision logic, add or update a fixture-backed test here.
- If the Swift side needs the same change, add a bullet to the README section **待同步到 Swift 端的行为修正** (behaviour fixes pending on the Swift side), in Chinese like the existing ones, naming the Python function, the Swift file and the regression fixture. Don't open PRs on gtop-gui without asking the owner.

## Releases

### Version and semver

- The version lives in one place: `__version__` in [src/gtop/__init__.py](src/gtop/__init__.py). `pyproject.toml` reads it through `[tool.hatch.version]`, and the TUI header and `gtop-tui --version` show it. Don't add a version anywhere else.
- Bug fixes get a patch release (`0.2.1` → `0.2.2`). New user-facing features get a minor release (`0.2.x` → `0.3.0`). Changes that break existing settings in `settings.json`, remove a command or key binding, or raise `requires-python` need the owner's decision first.
- Tags are `vX.Y.Z`, annotated, on a commit on `master`. The existing tags are `v0.2.0` and `v0.2.1`. `v0.1.0` was never tagged.

### When to release

Release a small version as soon as merged changes are worth one: a fix users will notice, or a new feature. Don't batch them for weeks. CI on `master` must be green. Pure refactors, tests, CI or docs changes don't need a release on their own.

### How to release

There is no release workflow and there are no release assets. A release is a tag plus a GitHub release whose notes users read, and users install straight from the tag with `uv tool install git+https://github.com/cliecy/gtop-tui@vX.Y.Z`.

1. Branch from the latest `origin/master`, for example `release/vX.Y.Z`. Bump `__version__` in `src/gtop/__init__.py`. In [CHANGELOG.md](CHANGELOG.md), rename both `Unreleased` / `未发布` headings to `[X.Y.Z] - YYYY-MM-DD`, add new empty ones above, and add upgrade notes if there are any. Run `uv run pytest -q`, `uv run gtop-tui --version` and `uv build -o "$(mktemp -d)"`. Open a PR and merge it once CI is green.
2. Tag the merge commit and push the tag:
   ```sh
   git fetch origin && git switch --detach origin/master
   git tag -a vX.Y.Z -m vX.Y.Z && git push origin vX.Y.Z
   ```
3. Write the notes (see below) to a file outside the repository, then publish:
   ```sh
   gh release create vX.Y.Z --verify-tag --title vX.Y.Z --notes-file <notes.md>
   ```

### After the release

Check all of these:

- `gh release view vX.Y.Z` shows the notes, and `gh release list` marks it **Latest**.
- `git ls-remote origin 'refs/tags/vX.Y.Z^{}'` prints the merge commit (the tag is annotated, so use the peeled `^{}` ref), and `gh run list --branch master --limit 1` is green for that commit.
- The tag installs and reports the right version, in a throwaway environment that doesn't touch the owner's installed copy:
  ```sh
  uvx --isolated --from git+https://github.com/cliecy/gtop-tui@vX.Y.Z gtop-tui --version
  ```

### Release notes

Follow the format of [v0.2.1](https://github.com/cliecy/gtop-tui/releases/tag/v0.2.1): a `## 中文` section, then a `## English` section with the same content, then the install line. Build the notes from the CHANGELOG section for this version, which you moved out of `Unreleased` in step 1.

- One bullet for each change a user can notice, saying what changed for them, not how the code changed. Prefix fixes with `修复：` / `Fix:`.
- An upgrade notes section in each language (`### 升级注意` / `### Upgrade notes`): how to upgrade (`uv tool install --force git+https://github.com/cliecy/gtop-tui@vX.Y.Z`, or the same with `pipx install --force`), and anything users must know, such as settings that changed or reset, new requirements on the remote hosts (`nvidia-smi`, Slurm versions), or a higher minimum Python. If there is nothing special, say that upgrading needs no other steps and settings are kept.
- The last line is `安装 / Install: \`uv tool install git+https://github.com/cliecy/gtop-tui@vX.Y.Z\``.

### CHANGELOG

[CHANGELOG.md](CHANGELOG.md) has a Chinese and an English part, matching the release notes. Each starts with an `Unreleased` section (`未发布` in the Chinese part). Every merged PR adds one line to both `Unreleased` sections, in the PR itself or right after merging. Changes users won't notice (tests, refactors, CI) get an `Internal:` / `内部：` prefix so the release notes can skip them. When you release, turn the `Unreleased` sections into the version sections as described above.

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
- It doesn't touch LICENSE, `.github/workflows/`, the version in `src/gtop/__init__.py` or the release process.
- It doesn't bundle unrelated changes, generated files, `uv.lock` or local settings, and it contains no real host names, user names or addresses.
- Parser changes come with fixture-backed tests. User-visible changes come with CHANGELOG lines and README updates (key bindings, commands).

If a PR meets everything except a small fix, ask the author to make it. Don't push to their branch without asking.
