# GTop TUI — 终端版 GPU / Slurm 集群实时监控

[macOS 原生应用 GTop (gtop-gui)](https://github.com/cliecy/gtop-gui) 的 Linux/终端版本：**同一个软件的多平台实现**。自动解析 `~/.ssh/config`，通过系统 `ssh`（ControlMaster 多路复用长连接）并发采集多台服务器的 `nvidia-smi` 状态与 Slurm 集群信息，汇总为一个 Textual TUI 实时看板。

核心逻辑（ssh 配置解析、探测脚本、nvidia-smi / Slurm 输出解析、过滤规则、调度状态机）从 Swift `GTopCore` 1:1 移植，行为规范由两端共享的测试 fixture（`tests/data/`）锁定。

## 核心特性

- **完整解析 `~/.ssh/config`**：`Include` 递归 + glob/花括号展开、多别名 `Host`、跳过通配符/排除项、识别 `# @group:` 注释分组，配置文件修改后自动热重载。
- **严格按需连接**：首次启动默认不连接任何主机；只连接你主动勾选（或规则包含）的主机，取消勾选立即断开 SSH 复用连接。
- **实时看板**：跨主机 GPU 矩阵（利用率 / 显存条形 + 历史 sparkline、温度、功耗、P-State）、每卡进程（用户 / 显存 / 运行时长 / 完整命令行）。
- **空闲 GPU 发现**：自定义算力/显存阈值，一键复制 `CUDA_VISIBLE_DEVICES=...`。
- **等空卡**：按 `w` 说明要几张卡（可限定主机、型号），同一台主机够数时通知你一次；脚本里用 `gtop-tui wait`。
- **作业通知**：我的 Slurm 作业开始运行或结束时通知（默认关闭，Slurm 视图按 `n` 开关）。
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
gtop-tui wait <别名>…  # 等到其中一台主机有足够的空闲 GPU
gtop-tui probe <别名>  # 单次采集一台主机并打印结果（--json 输出 JSON）
gtop-tui hosts         # 列出 ~/.ssh/config 解析出的主机与分组（--json 输出 JSON）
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
| `Esc` | 从详情/下钻返回上一层；关闭通知 |
| `w` | 等空卡：填写数量、主机、型号后开始；等待中再按一次取消 |
| `n` | Slurm 视图内：开关「我的作业」开始/结束通知 |
| `r` | 立即刷新全部监控主机 |
| `s` | 重新解析 ~/.ssh/config |
| `空格` | 选择器内勾选；其他视图暂停/恢复轮询 |
| `+` / `-` | 轮询间隔 |
| `c` | 复制（视视图不同：CUDA_VISIBLE_DEVICES / srun / ssh 命令） |
| `q` | 退出（自动断开 ControlMaster 连接） |

设置存于 `~/.config/gtop-tui/settings.json`（勾选的主机、过滤规则、空闲阈值、作业通知开关等）。

### 等空卡

同一台主机**连续两次**成功采样都至少有 N 张空闲卡时通知，只通知一次；采集失败的样本不算。「空闲」就是视图 `3` 用的那套阈值。Slurm 集群按单个节点的可调度空闲卡计算。

通知包括应用内提示、终端响铃和桌面通知：iTerm2、WezTerm、Ghostty、kitty 用终端自带的通知，其他终端在本机上用 macOS 通知或 Linux 的 `notify-send`。等待只针对已勾选的主机，退出程序后不保留。

### 脚本：`gtop-tui wait`

```sh
gtop-tui wait gpu-a gpu-b -n 2 --model 4090 --timeout 8h
```

阻塞到 `gpu-a` 或 `gpu-b` 上有 2 张空闲的 4090 为止。只连接命令行里写明的主机，空闲阈值取自设置文件。进度写到 stderr，结果写到 stdout，可直接 `eval`：

```sh
result=$(gtop-tui wait gpu-a gpu-b -n 2 --timeout 8h) && eval "$result" &&
  ssh "$GTOP_HOST" "CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=$CUDA_VISIBLE_DEVICES python train.py"
```

| 主机类型 | stdout |
|---|---|
| 普通主机 | `CUDA_VISIBLE_DEVICES=0,3`、`GTOP_HOST=gpu-a` |
| Slurm 登录节点 | `GTOP_HOST=login`、`GTOP_NODE=gpu-01`、`GTOP_SRUN='srun …'`；没有 `CUDA_VISIBLE_DEVICES`，它由 Slurm 分配给作业 |

编号是 `nvidia-smi` 的编号；混插不同型号的主机上要像上例那样加 `CUDA_DEVICE_ORDER=PCI_BUS_ID`，CUDA 的编号才与之一致。

| 退出码 | 含义 |
|---|---|
| `0` | 等到了 |
| `1` | 出错：所有主机从未采集成功，各失败至少 3 次 |
| `2` | 参数错误 |
| `124` | 超过 `--timeout`（秒数，或 `90s` / `30m` / `8h`；不写则一直等） |
| `130` / `143` | 被 Ctrl-C / SIGTERM 中断 |

> **`wait` 不会占用或预留 GPU。** 它退出后到你的程序启动前，别人仍可能先用上这些卡。

### JSON 输出

`gtop-tui probe <别名> --json` 和 `gtop-tui hosts --json` 向 stdout 输出一个 JSON 对象。以后可能增加字段；已有字段的名称、类型或含义若有变化，`schema` 会加 1。未知的值为 `null`。失败时 stdout 为空，原因在 stderr，退出码 1。

- `hosts`：`schema`、`hosts[]`：`alias`、`hostname`、`user`、`port`、`proxy_jump`、`group`、`monitored`、`source_file`。
- `probe`：`schema`、`alias`、`remote_hostname`、`remote_user`、`timestamp`（Unix 秒）、`latency_ms`、`gpus[]`、`slurm`（非 Slurm 主机为 `null`）。
  - `gpus[]`：`index`、`uuid`、`name`、`driver_version`、`idle`（按你的空闲阈值）、`utilization_percent`、`memory_used_mib`、`memory_total_mib`、`temperature_c`、`power_draw_w`、`power_limit_w`、`fan_percent`、`pstate`、`processes[]`（`pid`、`type`：`compute` / `graphics`、`user`、`command`、`memory_used_mib`、`elapsed`）。
  - `slurm.nodes[]`：`name`、`partitions`、`state`、`reason`、`gpu_type`、`gpus_total`、`gpus_allocated`、`gpus_free`（可调度的空闲卡）。
  - `slurm.partitions[]`：`name`、`default`、`available`、`time_limit`、`nodes`、`gpus_total`、`gpus_allocated`、`gpus_free`。
  - `slurm.jobs[]`：`id`、`user`、`mine`、`name`、`partition`、`state`、`gpus`、`elapsed`、`time_limit`、`nodes`、`reason`。`squeue` 失败时 `jobs` 为 `null`，不是空列表。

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
- **`squeue` 失败标记**：探测脚本（`nvidia_smi.py` `REMOTE_PROBE_SCRIPT`）在两种 `squeue` 都失败时
  输出 `__GTOP_SLURM_JOBS_FAILED__`，解析为 `SlurmClusterSnapshot.jobs_ok = False`，避免把失败当成空队列；
  对应 `NvidiaSMIParser.swift` / `SlurmModels.swift`。回归测试：`tests/test_watch.py`（基于 `slurm_scontrol_no_gres_tres.txt`）。
- **输出中途断开**：`ssh_client.py` `poll_host` 把没有 `__GTOP_END__` 的输出当作采集失败；对应 `SSHClient.swift`。
  回归测试：`tests/test_notifications.py`（基于 `slurm_login_full.txt`）。
- **无响应的 Slurm 节点**：`slurm.py` `_classify_node_state` 把以 `*` 结尾的状态（如 `idle*`）归为离线，不再算作空闲；
  `_parse_sinfo_node_fallback` 同时填充 `gpu_breakdown`，sinfo 回退时分区也能显示 GPU 型号。对应 `SlurmParser.swift`。
  回归测试：`tests/test_notifications.py`（基于 `slurm_sinfo_v1_fallback.txt`）。

## 许可证

[MIT](LICENSE)
