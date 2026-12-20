# GTop TUI — 终端版 GPU / Slurm 集群实时监控

[macOS 原生应用 GTop (gtop-gui)](https://github.com/cliecy/gtop-gui) 的 Linux/终端版本：**同一个软件的多平台实现**。自动解析 `~/.ssh/config`，通过系统 `ssh`（ControlMaster 多路复用长连接）并发采集多台服务器的 `nvidia-smi` 状态与 Slurm 集群信息，汇总为一个 Textual TUI 实时看板。

核心逻辑（ssh 配置解析、探测脚本、nvidia-smi / Slurm 输出解析、过滤规则、调度状态机）从 Swift `GTopCore` 1:1 移植，行为规范由两端共享的测试 fixture（`tests/data/`）锁定。

## 核心特性

- **完整解析 `~/.ssh/config`**：`Include` 递归 + glob/花括号展开、多别名 `Host`、跳过通配符/排除项、识别 `# @group:` 注释分组，配置文件修改后自动热重载。
- **严格按需连接**：首次启动默认不连接任何主机；只连接你主动勾选（或规则包含）的主机，取消勾选立即断开 SSH 复用连接。
- **实时看板**：跨主机 GPU 矩阵（利用率 / 显存条形 + 历史 sparkline、温度、功耗、P-State）、每卡进程（用户 / 显存 / 运行时长 / 完整命令行）。
- **空闲 GPU 发现**：自定义算力/显存阈值，一键复制 `CUDA_VISIBLE_DEVICES=...`。
- **Slurm 集群适配**：单次 SSH 往返采集 `scontrol/sinfo/squeue`，分区资源看板、节点 DRAIN 原因、作业队列与「我的作业」高亮、空闲节点 `srun` 命令复制；**实时下钻**：Slurm 节点行或你的作业行 Enter，自动在 `srun --jobid=<你的作业> --overlap` 与登录节点 SSH 直连之间回退，实时推 nvidia-smi，Esc 离开即停。
- **主机详情**：任一主机行（选择器/总览）Enter 进入单主机视图：连接信息、驱动、延迟、采样时间、该主机 GPU 矩阵与进程列表；离线/未监控主机也可查看（不改变勾选状态）。
- **低开销**：复用系统 `ssh`，完美兼容 `ProxyJump`、跳板机、`IdentityFile`、`ssh-agent`。

## 安装

```sh
uv tool install git+https://github.com/cliecy/gtop-tui   # 或 pipx install git+...
# 本地开发模式（源码修改即生效）：
uv tool install -e ~/Projects/gtop-tui

# 日常使用建议 alias 接管 gtop（不影响 gsched 等其他工具）：
echo "alias gtop='gtop-tui'" >> ~/.zshrc
```

## 使用

```sh
gtop-tui              # 启动 TUI
gtop-tui probe <别名>  # 单次采集一台主机并打印结果（调试用）
gtop-tui hosts         # 列出 ~/.ssh/config 解析出的主机与分组
```

TUI 内快捷键：

| 按键 | 功能 |
|---|---|
| `1` | 主机选择器（空格勾选/取消，`a` 全选所见，`u` 全部取消） |
| `2` | 集群总览 + GPU 矩阵 |
| `3` | 空闲 GPU 发现（`c` 复制 CUDA_VISIBLE_DEVICES） |
| `4` | 集群进程汇总 |
| `5` | Slurm 分区 / 节点 / 作业队列（`c` 复制空闲节点 srun 命令） |
| `Enter` | 行内钻取：主机行→主机详情；Slurm 节点行→实时 nvidia-smi 下钻；你的作业行→作业内 --overlap 探测 |
| `Esc` | 从详情/下钻返回上一层 |
| `r` | 立即刷新全部监控主机 |
| `s` | 重新解析 ~/.ssh/config |
| `空格` | 选择器内勾选；其他视图暂停/恢复轮询 |
| `+` / `-` | 轮询间隔 |
| `c` | 复制（视视图不同：CUDA_VISIBLE_DEVICES / srun / ssh 命令） |
| `q` | 退出（自动断开 ControlMaster 连接） |

设置存于 `~/.config/gtop-tui/settings.json`（勾选的主机、过滤规则、空闲阈值等）。

## 开发

```sh
uv sync
uv run pytest
uv run gtop-tui

# 无头模式集成验证（真实主机轮询 + 截图）：
uv run python scripts/screenshot.py <你的主机别名>
```

维护与发版流程见 [AGENTS.md](AGENTS.md)，改动记录见 [CHANGELOG.md](CHANGELOG.md)。

## 与 macOS 版的关系

| | macOS (gtop-gui) | Linux (gtop-tui) |
|---|---|---|
| 核心 | Swift `GTopCore` | Python 移植（`src/gtop/`） |
| 前端 | SwiftUI + Swift Charts | Textual TUI |
| 行为规范 | 共享 fixture（`Tests/GTopCoreTests` ↔ `tests/data/`） | 同左 |

修改解析/判定逻辑时，请同步两端并保持 fixture 测试通过。

### 待同步到 Swift 端的行为修正

- **Slurm "Gres-only" 集群适配**（Slurm 26.05 Gres-only 形态实测）：
  `scontrol` 输出的 `CfgTRES`/`AllocTRES` 不含 `gres/gpu`，也无 `GresUsed=` 时，
  Python 端（`slurm.py` `SlurmParser.parse`）已改为从运行中作业反推每节点占卡数
  （复用 sinfo 回退用的 `enrichFallbackNodesWithJobs` 逻辑）；
  Swift `SlurmParser.swift` 同样条件下的修正待在 macOS 上同步编译验证。
  回归 fixture：`tests/data/slurm_scontrol_no_gres_tres.txt`。
- **pam_slurm_adopt 提示修复**：`probe_slurm_node_live_gpu` 直接 SSH 失败时，
  原两端实现只检查摘要后的最后一行 stderr，尾随的 `Connection closed`
  会吞掉真因 `Access denied by pam_slurm_adopt`；Python 端已改为检查完整
  stderr 并给出可操作提示（有活跃作业时走 `srun --jobid --overlap`）。
  `SSHClient.swift` 同待同步。实测集群：pam_slurm_adopt 要求节点上有活跃作业才允许登录。

## 许可证

[MIT](LICENSE)
