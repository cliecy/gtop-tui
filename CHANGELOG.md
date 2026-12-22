# Changelog

[中文](#中文) · [English](#english)

本文件记录 gtop-tui 面向用户的改动。每合并一个 PR，在「未发布」和 "Unreleased" 下各加一条；发版时 `scripts/prepare_release.py` 把这两段移到新版本号下，GitHub release notes 由此自动生成（流程见 [AGENTS.md](AGENTS.md)）。

This file records user-visible changes to gtop-tui. Every merged PR adds one line under both 未发布 and Unreleased. At release time `scripts/prepare_release.py` moves them under the new version, and the GitHub release notes are generated from them (see [AGENTS.md](AGENTS.md)).

## 中文

### 未发布

- 内部：新增 `AGENTS.md` 维护指南与本 `CHANGELOG.md`。
- 内部：合并发版 PR 后由 GitHub Actions 自动构建、打 tag 并发布；新增 PR 合并检查。

### [0.2.1] - 2026-12-17

- 修复：按 PATH 查找 `ssh`，NixOS 等没有 `/usr/bin/ssh` 的系统现在可以正常连接。
- 修复：实时下钻的错误提示不再被截断，`pam_slurm_adopt` 拒绝登录时会显示完整、可操作的指引。
- 新增 GitHub Actions CI（Python 3.11 / 3.14）。

### [0.2.0] - 2026-12-17

- 新增主机详情视图：查看单台主机的 GPU 与进程详情。
- 新增 Slurm 节点 / 作业实时下钻：从集群视图直接查看节点和作业的实时 GPU 使用情况。

### 0.1.0 - 2026-11-29（未打 tag，未发 release）

- 首个版本：macOS GTop 核心逻辑的 Textual TUI 移植，包括 `~/.ssh/config` 解析、`nvidia-smi` 与 Slurm 采集、过滤规则，以及 `gtop-tui probe` / `gtop-tui hosts` 命令。

## English

### Unreleased

- Internal: added the `AGENTS.md` maintenance guide and this `CHANGELOG.md`.
- Internal: merging the release PR now builds, tags and publishes the release through GitHub Actions; added merge checks for pull requests.

### [0.2.1] - 2026-12-17

- Fix: `ssh` is now looked up on `PATH`, so systems without `/usr/bin/ssh` (e.g. NixOS) can connect.
- Fix: live drill-down error hints are no longer truncated; a `pam_slurm_adopt` denial now shows the full, actionable guidance.
- Added GitHub Actions CI (Python 3.11 / 3.14).

### [0.2.0] - 2026-12-17

- New host detail view: per-host GPU and process details.
- New live Slurm node / job drill-down: inspect real-time GPU usage of nodes and jobs straight from the cluster view.

### 0.1.0 - 2026-11-29 (never tagged or released)

- First version: Textual TUI port of the macOS GTop core, with `~/.ssh/config` parsing, `nvidia-smi` and Slurm collection, filter rules, and the `gtop-tui probe` / `gtop-tui hosts` commands.

[0.2.1]: https://github.com/cliecy/gtop-tui/releases/tag/v0.2.1
[0.2.0]: https://github.com/cliecy/gtop-tui/releases/tag/v0.2.0
