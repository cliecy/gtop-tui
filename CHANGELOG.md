# Changelog

[中文](#中文) · [English](#english)

本文件记录 gtop-tui 面向用户的改动。每合并一个 PR，在「未发布」和 "Unreleased" 下各加一条；发版时 `scripts/prepare_release.py` 把这两段移到新版本号下，GitHub release notes 由此自动生成（流程见 [AGENTS.md](AGENTS.md)）。

This file records user-visible changes to gtop-tui. Every merged PR adds one line under both 未发布 and Unreleased. At release time `scripts/prepare_release.py` moves them under the new version, and the GitHub release notes are generated from them (see [AGENTS.md](AGENTS.md)).

## 中文

### 未发布

- 内部：程序关闭过程中不再触发界面刷新和通知，消除一处偶发的测试失败。

### [1.0.0] - 2026-12-23

- 新增「等空卡」：按 `w` 填写需要几张 GPU（可限定主机和型号），同一台主机够数时通知你一次，包括应用内提示、终端响铃，以及终端或系统支持时的桌面通知。
- 新增 `gtop-tui wait`：在脚本里等空闲 GPU，等到后输出主机名和 `CUDA_VISIBLE_DEVICES`（Slurm 集群输出节点名和 `srun` 命令），超时和出错有各自的退出码。它不会占用或预留 GPU。
- 新增 `gtop-tui probe --json` 和 `gtop-tui hosts --json`，字段稳定并有文档；不加 `--json` 时输出不变。
- 新增 Slurm「我的作业」开始、结束通知，默认关闭，在 Slurm 视图按 `n` 开关。
- 修复：1% 及以下的利用率和显存占用不再被放大 100 倍显示（1% 曾显示为 100%，0.5% 曾显示为 50%）。
- 修复：取消勾选主机后立即断开 SSH 连接；以前手动勾选的主机会再保持约 90 秒。
- 修复：看板开着时运行 `gtop-tui probe`，不再切断看板的连接；再开一个 gtop-tui，也不再删除前一个正在使用的临时文件。
- 修复：采集中途断线时显示为异常，不再把残缺数据当成完整结果。
- 修复：无响应的 Slurm 节点（如 `idle*`）不再算作有空闲 GPU。
- 修复：监控多个用户名不同的 Slurm 集群时，每个集群都能正确高亮「我的作业」。
- 修复：表格列宽随内容更新，较长的数值不再被截断。
- 内部：新增 `AGENTS.md` 维护指南与本 `CHANGELOG.md`。
- 内部：合并发版 PR 后由 GitHub Actions 自动构建、打 tag 并发布；新增 PR 合并检查。

#### 升级注意

- 没有不兼容改动。主版本号表示这次更新的规模，设置、快捷键和命令照常使用。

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

- Internal: no screen refresh or notice runs while the app is shutting down, which fixes an occasional test failure.

### [1.0.0] - 2026-12-23

- New free GPU watch: press `w`, say how many GPUs you need (optionally on which hosts and which model), and get told once when one host has enough. It notifies in the app, with the terminal bell, and on the desktop where the terminal or system supports it.
- New `gtop-tui wait`: wait for free GPUs from a script. It prints the host and `CUDA_VISIBLE_DEVICES` when they are there (on Slurm, the node and an `srun` command), and timeout and errors have their own exit codes. It does not occupy or reserve the GPUs.
- New `gtop-tui probe --json` and `gtop-tui hosts --json` with stable, documented fields. Without `--json` the output is unchanged.
- New notices when your own Slurm jobs start or end. Off by default; press `n` in the Slurm view to switch them on or off.
- Fix: utilization and memory use of 1% or less is no longer shown 100 times too large (1% used to show as 100%, 0.5% as 50%).
- Fix: unselecting a host now closes its SSH connection at once. Hosts selected by hand used to stay connected for about 90 seconds.
- Fix: running `gtop-tui probe` no longer cuts the connections of an open dashboard, and starting a second gtop-tui no longer deletes temporary files the first one is using.
- Fix: a connection lost half way through a sample now shows as an error instead of passing partial data off as complete.
- Fix: Slurm nodes that do not respond (such as `idle*`) no longer count as having free GPUs.
- Fix: with several Slurm clusters under different user names, your own jobs are now highlighted correctly on each of them.
- Fix: table columns now grow with their content, so longer values are no longer cut off.
- Internal: added the `AGENTS.md` maintenance guide and this `CHANGELOG.md`.
- Internal: merging the release PR now builds, tags and publishes the release through GitHub Actions; added merge checks for pull requests.

#### Upgrade notes

- Nothing breaks. The major version marks the size of this update; settings, key bindings and commands keep working.

### [0.2.1] - 2026-12-17

- Fix: `ssh` is now looked up on `PATH`, so systems without `/usr/bin/ssh` (e.g. NixOS) can connect.
- Fix: live drill-down error hints are no longer truncated; a `pam_slurm_adopt` denial now shows the full, actionable guidance.
- Added GitHub Actions CI (Python 3.11 / 3.14).

### [0.2.0] - 2026-12-17

- New host detail view: per-host GPU and process details.
- New live Slurm node / job drill-down: inspect real-time GPU usage of nodes and jobs straight from the cluster view.

### 0.1.0 - 2026-11-29 (never tagged or released)

- First version: Textual TUI port of the macOS GTop core, with `~/.ssh/config` parsing, `nvidia-smi` and Slurm collection, filter rules, and the `gtop-tui probe` / `gtop-tui hosts` commands.

[1.0.0]: https://github.com/cliecy/gtop-tui/releases/tag/v1.0.0
[0.2.1]: https://github.com/cliecy/gtop-tui/releases/tag/v0.2.1
[0.2.0]: https://github.com/cliecy/gtop-tui/releases/tag/v0.2.0
