"""Core data models — faithful Python port of GTopCore/Models.swift.

Behavior spec (assertions, thresholds, group resolution order, formatting)
is shared 1:1 with the macOS GTop app; the JSON fixtures under tests/data
are the contract both implementations must satisfy.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional
import uuid


# ---------------------------------------------------------------------------
# SSH Host Configuration
# ---------------------------------------------------------------------------

@dataclass
class SSHHostConfig:
    """One concrete (non-wildcard) Host block from ~/.ssh/config."""
    alias: str
    host_name: Optional[str] = None
    user: Optional[str] = None
    port: Optional[int] = None
    proxy_jump: Optional[str] = None
    identity_file: Optional[str] = None
    source_file: str = "~/.ssh/config"
    comment_group: Optional[str] = None

    @property
    def source_file_name(self) -> str:
        return Path(self.source_file).name

    @property
    def connection_summary(self) -> str:
        host = self.host_name or self.alias
        user_prefix = f"{self.user}@" if self.user else ""
        port_suffix = f":{self.port}" if (self.port is not None and self.port != 22) else ""
        return f"{user_prefix}{host}{port_suffix}"


# ---------------------------------------------------------------------------
# GPU Metrics & Processes
# ---------------------------------------------------------------------------

class GPUProcessType(str, Enum):
    compute = "Compute"
    graphics = "Graphics"

    @property
    def short_label(self) -> str:
        return "C" if self is GPUProcessType.compute else "G"


@dataclass
class GPUProcess:
    gpu_uuid: str
    gpu_index: int
    pid: int
    type: GPUProcessType
    user: str
    process_name: str
    command_line: str
    used_memory_mib: Optional[float] = None
    elapsed_time: Optional[str] = None

    @property
    def id(self) -> str:
        return f"{self.gpu_uuid}-{self.pid}-{self.type.value}"

    @property
    def display_name(self) -> str:
        trimmed = self.command_line.strip()
        if trimmed:
            return trimmed
        return Path(self.process_name).name

    @property
    def short_executable(self) -> str:
        base = Path(self.process_name).name
        return base if base else self.process_name


@dataclass
class GPUMetric:
    index: int
    uuid: str
    name: str
    driver_version: str
    gpu_utilization: Optional[float] = None
    memory_utilization: Optional[float] = None
    memory_used_mib: Optional[float] = None
    memory_total_mib: Optional[float] = None
    temperature_c: Optional[float] = None
    power_draw_w: Optional[float] = None
    power_limit_w: Optional[float] = None
    fan_speed_percent: Optional[float] = None
    pstate: Optional[str] = None
    processes: list[GPUProcess] = field(default_factory=list)

    @property
    def id(self) -> str:
        return self.uuid if self.uuid else f"gpu-{self.index}"

    @property
    def memory_percent(self) -> float:
        if self.memory_used_mib is None or self.memory_total_mib is None or self.memory_total_mib <= 0:
            return 0
        return min(max((self.memory_used_mib / self.memory_total_mib) * 100.0, 0), 100)

    @property
    def power_percent(self) -> Optional[float]:
        if self.power_draw_w is None or self.power_limit_w is None or self.power_limit_w <= 0:
            return None
        return min(max((self.power_draw_w / self.power_limit_w) * 100.0, 0), 100)

    @property
    def short_name(self) -> str:
        cleaned = self.name
        for prefix in ("NVIDIA GeForce ", "NVIDIA ", "Tesla "):
            if cleaned.startswith(prefix):
                cleaned = cleaned[len(prefix):]
        for needle, repl in (("-SXM4-", " "), ("-SXM5-", " "), ("-PCIE-", " "), (" PCIe", "")):
            cleaned = cleaned.replace(needle, repl)
        return cleaned.strip()

    def is_idle(self, threshold: IdleThreshold) -> bool:
        util = self.gpu_utilization if self.gpu_utilization is not None else 0
        mem_pct = self.memory_percent
        mem_mib = self.memory_used_mib if self.memory_used_mib is not None else 0
        util_ok = util <= threshold.max_gpu_utilization
        mem_ok = mem_pct <= threshold.max_memory_percent or mem_mib <= threshold.max_memory_mib
        if threshold.require_no_processes and self.processes:
            return False
        return util_ok and mem_ok


@dataclass
class GPUSamplePoint:
    timestamp: float
    gpu_utilization: float
    memory_percent: float
    temperature_c: float
    power_draw_w: float
    fan_speed_percent: Optional[float] = None


# ---------------------------------------------------------------------------
# Host Snapshot & Live State
# ---------------------------------------------------------------------------

@dataclass
class HostPollSnapshot:
    gpus: list[GPUMetric]
    latency_ms: int
    remote_hostname: Optional[str] = None
    remote_username: Optional[str] = None
    slurm: Optional[SlurmClusterSnapshot] = None      # noqa: F821 (fwd ref, resolved below)
    timestamp: float = 0.0


class HostConnectionStatus:
    """Mirrors the Swift enum; kept as plain classes + tag for easy serialization."""
    IDLE = ("idle", "未连接")
    CONNECTING = ("connecting", "连接中")
    ONLINE = ("online", "在线")
    NO_GPU = ("no_gpu", "无 NVIDIA GPU")
    PAUSED = ("paused", "已暂停")
    ERROR = ("error", "异常")

    def __init__(self, tag: str, label: str, detail: Optional[str] = None):
        self.tag = tag
        self.label = label
        self.detail = detail

    @classmethod
    def idle(cls) -> "HostConnectionStatus":
        return cls(*cls.IDLE)

    @classmethod
    def connecting(cls) -> "HostConnectionStatus":
        return cls(*cls.CONNECTING)

    @classmethod
    def online(cls) -> "HostConnectionStatus":
        return cls(*cls.ONLINE)

    @classmethod
    def no_gpu(cls) -> "HostConnectionStatus":
        return cls(*cls.NO_GPU)

    @classmethod
    def error(cls, detail: str) -> "HostConnectionStatus":
        return cls(*cls.ERROR, detail=detail)

    @property
    def is_online(self) -> bool:
        return self.tag == "online"

    @property
    def error_detail(self) -> Optional[str]:
        return self.detail

    def __repr__(self) -> str:  # pragma: no cover
        return f"HostConnectionStatus({self.tag})"


@dataclass
class HostMonitorState:
    config: SSHHostConfig
    status: HostConnectionStatus = field(default_factory=HostConnectionStatus.idle)
    remote_hostname: Optional[str] = None
    remote_username: Optional[str] = None
    gpus: list[GPUMetric] = field(default_factory=list)
    slurm: Optional[SlurmClusterSnapshot] = None      # noqa: F821
    history_by_gpu: dict[str, list[GPUSamplePoint]] = field(default_factory=dict)
    host_history: list[GPUSamplePoint] = field(default_factory=list)
    last_updated: Optional[float] = None
    latency_ms: Optional[int] = None
    consecutive_failures: int = 0
    is_monitored: bool = False
    effective_group: str = "默认分组"
    match_reason: str = ""
    matched_rule_id: Optional[str] = None

    @property
    def id(self) -> str:
        return self.config.alias

    @property
    def is_slurm_cluster(self) -> bool:
        return self.slurm is not None

    @property
    def total_managed_gpu_count(self) -> int:
        if self.slurm is not None and self.slurm.total_gpus > 0:
            return self.slurm.total_gpus
        return len(self.gpus)

    @property
    def effective_load_percent(self) -> float:
        if self.slurm is not None and self.slurm.total_gpus > 0:
            return self.slurm.allocation_percent
        return self.average_gpu_utilization

    @property
    def average_gpu_utilization(self) -> float:
        values = [g.gpu_utilization for g in self.gpus if g.gpu_utilization is not None]
        if not values:
            return 0
        return sum(values) / len(values)

    @property
    def total_memory_used_mib(self) -> float:
        return sum(g.memory_used_mib for g in self.gpus if g.memory_used_mib is not None)

    @property
    def total_memory_total_mib(self) -> float:
        return sum(g.memory_total_mib for g in self.gpus if g.memory_total_mib is not None)

    @property
    def memory_percent(self) -> float:
        if self.total_memory_total_mib <= 0:
            return 0
        return (self.total_memory_used_mib / self.total_memory_total_mib) * 100.0

    @property
    def max_temperature_c(self) -> Optional[float]:
        temps = [g.temperature_c for g in self.gpus if g.temperature_c is not None]
        return max(temps) if temps else None

    @property
    def total_power_draw_w(self) -> float:
        return sum(g.power_draw_w for g in self.gpus if g.power_draw_w is not None)

    @property
    def total_power_limit_w(self) -> float:
        return sum(g.power_limit_w for g in self.gpus if g.power_limit_w is not None)

    @property
    def driver_version(self) -> Optional[str]:
        return self.gpus[0].driver_version if self.gpus else None

    @property
    def all_processes(self) -> list[GPUProcess]:
        return [p for g in self.gpus for p in g.processes]

    @property
    def active_users(self) -> list[str]:
        return sorted({p.user for p in self.all_processes})

    def idle_gpus(self, threshold: IdleThreshold) -> list[GPUMetric]:
        return [g for g in self.gpus if g.is_idle(threshold)]


# ---------------------------------------------------------------------------
# Filter Rules & Settings
# ---------------------------------------------------------------------------

class RuleAction(str, Enum):
    include = "include"
    exclude = "exclude"

    @property
    def display_name(self) -> str:
        return "包含并监控" if self is RuleAction.include else "排除不连接"


class RuleMatchField(str, Enum):
    alias = "alias"
    host_name = "hostName"
    user = "user"
    proxy_jump = "proxyJump"
    source_file = "sourceFile"
    any = "any"

    @property
    def display_name(self) -> str:
        return {
            RuleMatchField.alias: "Host 别名",
            RuleMatchField.host_name: "HostName 地址",
            RuleMatchField.user: "User 用户名",
            RuleMatchField.proxy_jump: "ProxyJump 跳板",
            RuleMatchField.source_file: "配置文件名",
            RuleMatchField.any: "任意字段",
        }[self]


class RuleMatchMode(str, Enum):
    glob = "glob"
    contains = "contains"
    prefix = "prefix"
    suffix = "suffix"
    regex = "regex"

    @property
    def display_name(self) -> str:
        return {
            RuleMatchMode.glob: "通配符 (* / ?)",
            RuleMatchMode.contains: "包含文本",
            RuleMatchMode.prefix: "前缀匹配",
            RuleMatchMode.suffix: "后缀匹配",
            RuleMatchMode.regex: "正则表达式",
        }[self]


@dataclass
class HostFilterRule:
    name: str
    pattern: str
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    is_enabled: bool = True
    action: RuleAction = RuleAction.include
    field: RuleMatchField = RuleMatchField.alias
    mode: RuleMatchMode = RuleMatchMode.glob
    assign_group: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "isEnabled": self.is_enabled,
            "action": self.action.value,
            "field": self.field.value,
            "mode": self.mode.value,
            "pattern": self.pattern,
            "assignGroup": self.assign_group,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "HostFilterRule":
        return cls(
            id=d.get("id") or str(uuid.uuid4()),
            name=d.get("name", ""),
            is_enabled=d.get("isEnabled", True),
            action=RuleAction(d.get("action", "include")),
            field=RuleMatchField(d.get("field", "alias")),
            mode=RuleMatchMode(d.get("mode", "glob")),
            pattern=d.get("pattern", ""),
            assign_group=d.get("assignGroup", ""),
        )


class ManualHostOverride(str, Enum):
    auto = "auto"
    force_enable = "forceEnable"
    force_disable = "forceDisable"

    @property
    def display_name(self) -> str:
        return {
            ManualHostOverride.auto: "跟随规则",
            ManualHostOverride.force_enable: "强制监控",
            ManualHostOverride.force_disable: "强制禁用",
        }[self]


@dataclass
class IdleThreshold:
    max_gpu_utilization: float = 10
    max_memory_percent: float = 10
    max_memory_mib: float = 1024
    require_no_processes: bool = False

    def to_dict(self) -> dict:
        return {
            "maxGPUUtilization": self.max_gpu_utilization,
            "maxMemoryPercent": self.max_memory_percent,
            "maxMemoryMiB": self.max_memory_mib,
            "requireNoProcesses": self.require_no_processes,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "IdleThreshold":
        return cls(
            max_gpu_utilization=float(d.get("maxGPUUtilization", 10)),
            max_memory_percent=float(d.get("maxMemoryPercent", 10)),
            max_memory_mib=float(d.get("maxMemoryMiB", 1024)),
            require_no_processes=bool(d.get("requireNoProcesses", False)),
        )


@dataclass
class AppSettings:
    ssh_config_path: str = "~/.ssh/config"
    refresh_interval_seconds: float = 3.0
    ssh_timeout_seconds: float = 10.0
    history_length: int = 120
    rules: list[HostFilterRule] = field(default_factory=lambda: AppSettings.default_rules())
    manual_overrides: dict[str, ManualHostOverride] = field(default_factory=dict)
    custom_groups: dict[str, str] = field(default_factory=dict)
    auto_connect_when_no_include_rules: bool = False
    idle_threshold: IdleThreshold = field(default_factory=IdleThreshold)
    show_menu_bar_extra: bool = True
    slurm_job_notifications: bool = False

    @staticmethod
    def default_rules() -> list[HostFilterRule]:
        return [
            HostFilterRule(
                name="排除代码托管与常见非 GPU 主机",
                is_enabled=True,
                action=RuleAction.exclude,
                field=RuleMatchField.any,
                mode=RuleMatchMode.glob,
                pattern="*github.com,*gitlab*,*bitbucket*,*gitee*,bastion*,jump*",
                assign_group="",
            ),
            HostFilterRule(
                name="GPU 关键词示例（默认关闭，按需开启）",
                is_enabled=False,
                action=RuleAction.include,
                field=RuleMatchField.alias,
                mode=RuleMatchMode.glob,
                pattern="*gpu*,*cuda*,*a100*,*h100*,*h200*,*4090*,*5090*,*3090*,*train*",
                assign_group="GPU 集群",
            ),
        ]

    def to_dict(self) -> dict:
        return {
            "sshConfigPath": self.ssh_config_path,
            "refreshIntervalSeconds": self.refresh_interval_seconds,
            "sshTimeoutSeconds": self.ssh_timeout_seconds,
            "historyLength": self.history_length,
            "rules": [r.to_dict() for r in self.rules],
            "manualOverrides": {k: v.value for k, v in self.manual_overrides.items()},
            "customGroups": dict(self.custom_groups),
            "autoConnectWhenNoIncludeRules": self.auto_connect_when_no_include_rules,
            "idleThreshold": self.idle_threshold.to_dict(),
            "showMenuBarExtra": self.show_menu_bar_extra,
            "slurmJobNotifications": self.slurm_job_notifications,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "AppSettings":
        overrides_raw = d.get("manualOverrides", {})
        overrides = {k: ManualHostOverride(v) for k, v in overrides_raw.items()}
        return cls(
            ssh_config_path=d.get("sshConfigPath", "~/.ssh/config"),
            refresh_interval_seconds=float(d.get("refreshIntervalSeconds", 3.0)),
            ssh_timeout_seconds=float(d.get("sshTimeoutSeconds", 10.0)),
            history_length=int(d.get("historyLength", 120)),
            rules=[HostFilterRule.from_dict(r) for r in d.get("rules", [])],
            manual_overrides=overrides,
            custom_groups=dict(d.get("customGroups", {})),
            auto_connect_when_no_include_rules=bool(d.get("autoConnectWhenNoIncludeRules", False)),
            idle_threshold=IdleThreshold.from_dict(d.get("idleThreshold", {})),
            show_menu_bar_extra=bool(d.get("showMenuBarExtra", True)),
            slurm_job_notifications=bool(d.get("slurmJobNotifications", False)),
        )


@dataclass
class GroupSummary:
    name: str
    total_hosts: int
    online_hosts: int
    total_gpus: int
    idle_gpus: int

    @property
    def id(self) -> str:
        return self.name


@dataclass
class HostRuleEvaluation:
    is_monitored: bool
    group: str
    matched_rule_id: Optional[str]
    reason: str


# ---------------------------------------------------------------------------
# Formatting Helpers
# ---------------------------------------------------------------------------

class Formatters:
    @staticmethod
    def memory_mib(mib: Optional[float]) -> str:
        if mib is None:
            return "—"
        if mib >= 1024:
            return f"{mib / 1024.0:.1f} GiB"
        return f"{mib:.0f} MiB"

    @staticmethod
    def memory_pair(used_mib: Optional[float], total_mib: Optional[float]) -> str:
        if used_mib is None or total_mib is None or total_mib <= 0:
            return "—"
        if total_mib >= 1024:
            return f"{used_mib / 1024.0:.1f} / {total_mib / 1024.0:.1f} GiB"
        return f"{used_mib:.0f} / {total_mib:.0f} MiB"

    @staticmethod
    def percent(value: Optional[float]) -> str:
        if value is None:
            return "—"
        return f"{value:.0f}%"

    @staticmethod
    def temperature(value: Optional[float]) -> str:
        if value is None:
            return "—"
        return f"{value:.0f}°C"

    @staticmethod
    def power(draw: Optional[float], limit: Optional[float]) -> str:
        if draw is not None:
            if limit is not None and limit > 0:
                return f"{draw:.0f} / {limit:.0f}W"
            return f"{draw:.0f}W"
        return "—"
