"""Slurm cluster models + parsers — port of GTopCore/SlurmModels.swift & SlurmParser.swift.

Parses `scontrol show node -o`, `sinfo` (partition table + node fallback),
and `squeue` (V2 `-O` and V1 `-o` formats), plus hostlist expansion like
`gpu-[01-03,05]`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from .models import GPUMetric

_KEY_RE = re.compile(r"^[A-Za-z0-9_]+$")


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class SlurmNodeStateCategory(str, Enum):
    idle = "idle"
    mixed = "mixed"
    allocated = "allocated"
    draining = "draining"
    down = "down"
    other = "other"

    @property
    def display_name(self) -> str:
        return {
            SlurmNodeStateCategory.idle: "空闲",
            SlurmNodeStateCategory.mixed: "部分占用",
            SlurmNodeStateCategory.allocated: "已满载",
            SlurmNodeStateCategory.draining: "排空中",
            SlurmNodeStateCategory.down: "离线/维护",
            SlurmNodeStateCategory.other: "其他",
        }[self]

    @property
    def is_schedulable(self) -> bool:
        return self in (SlurmNodeStateCategory.idle, SlurmNodeStateCategory.mixed, SlurmNodeStateCategory.allocated)


@dataclass
class SlurmGPUTypeCount:
    type: str
    total: int
    allocated: int

    @property
    def free(self) -> int:
        return max(0, self.total - self.allocated)

    @property
    def id(self) -> str:
        return self.type


@dataclass
class SlurmNodeMetric:
    name: str
    partitions: list[str]
    raw_state: str
    state_category: SlurmNodeStateCategory
    reason: Optional[str] = None
    gpu_type: str = ""
    total_gpus: int = 0
    allocated_gpus: int = 0
    gpu_breakdown: list[SlurmGPUTypeCount] = field(default_factory=list)
    cpus_allocated: int = 0
    cpus_total: int = 0
    cpu_load: Optional[float] = None
    memory_allocated_mib: int = 0
    memory_total_mib: int = 0

    @property
    def id(self) -> str:
        return self.name

    @property
    def free_gpus(self) -> int:
        if not self.state_category.is_schedulable:
            return 0
        return max(0, self.total_gpus - self.allocated_gpus)

    @property
    def has_free_gpus(self) -> bool:
        return self.free_gpus > 0

    @property
    def gpu_allocation_percent(self) -> float:
        if self.total_gpus <= 0:
            return 0
        return min(100.0, (self.allocated_gpus / self.total_gpus) * 100.0)

    @property
    def cpu_allocation_percent(self) -> float:
        if self.cpus_total <= 0:
            return 0
        return min(100.0, (self.cpus_allocated / self.cpus_total) * 100.0)

    @property
    def memory_allocation_percent(self) -> float:
        if self.memory_total_mib <= 0:
            return 0
        return min(100.0, (self.memory_allocated_mib / self.memory_total_mib) * 100.0)

    def suggested_srun_command(self, preferred_partition: Optional[str] = None, gpu_count: int = 1) -> str:
        part = preferred_partition or (self.partitions[0] if self.partitions else None)
        part_flag = f"-p {part} " if part else ""
        req_gpus = max(1, min(gpu_count, max(1, self.free_gpus)))
        return f"srun {part_flag}-w {self.name} --gres=gpu:{req_gpus} --pty bash"


@dataclass
class SlurmPartitionSummary:
    name: str
    total_nodes: int
    available_nodes: int
    total_gpus: int
    allocated_gpus: int
    free_gpus: int
    gpu_types: list[str]
    is_default: bool = False
    availability: str = "up"
    time_limit: Optional[str] = None

    @property
    def id(self) -> str:
        return self.name

    @property
    def allocation_percent(self) -> float:
        if self.total_gpus <= 0:
            return 0
        return min(100.0, (self.allocated_gpus / self.total_gpus) * 100.0)


class SlurmJobState(str, Enum):
    running = "running"
    pending = "pending"
    completing = "completing"
    other = "other"

    @property
    def is_running(self) -> bool:
        return self is SlurmJobState.running

    @property
    def is_pending(self) -> bool:
        return self is SlurmJobState.pending

    def short_label(self, raw: str = "") -> str:
        return {
            SlurmJobState.running: "运行中",
            SlurmJobState.pending: "排队中",
            SlurmJobState.completing: "收尾中",
            SlurmJobState.other: raw or "其他",
        }[self]


@dataclass
class SlurmJobMetric:
    job_id: str
    user: str
    name: str
    partition: str
    raw_state: str
    state: SlurmJobState
    elapsed_time: str
    time_limit: str
    node_list_raw: str
    expanded_nodes: list[str]
    reason: str
    gpu_count: int
    gpu_type: Optional[str] = None
    num_nodes: int = 1
    num_cpus: int = 0

    @property
    def id(self) -> str:
        return self.job_id

    def is_owned_by(self, current_user: Optional[str]) -> bool:
        if not current_user:
            return False
        return self.user.lower() == current_user.lower()

    @property
    def primary_node(self) -> Optional[str]:
        return self.expanded_nodes[0] if self.expanded_nodes else None

    @property
    def short_label(self) -> str:
        return self.state.short_label(self.raw_state)


@dataclass
class SlurmUserUsage:
    user: str
    running_gpus: int
    pending_gpus: int
    running_jobs: int
    pending_jobs: int

    @property
    def id(self) -> str:
        return self.user


class SlurmLiveProbeMethod(str, Enum):
    srun_overlap = "srunOverlap"
    direct_node_ssh = "directNodeSSH"
    demo = "demo"

    @property
    def display_name(self) -> str:
        return {
            SlurmLiveProbeMethod.srun_overlap: "srun --overlap 作业内探测",
            SlurmLiveProbeMethod.direct_node_ssh: "登录节点 SSH 直连计算节点",
            SlurmLiveProbeMethod.demo: "演示数据",
        }[self]


@dataclass
class SlurmLiveNodeSnapshot:
    node_name: str
    job_id: Optional[str]
    method: SlurmLiveProbeMethod
    gpus: list[GPUMetric]
    latency_ms: int
    timestamp: float = 0.0


@dataclass
class SlurmClusterSnapshot:
    current_user: Optional[str]
    nodes: list[SlurmNodeMetric] = field(default_factory=list)
    partitions: list[SlurmPartitionSummary] = field(default_factory=list)
    jobs: list[SlurmJobMetric] = field(default_factory=list)
    jobs_ok: bool = True    # False: squeue failed, so `jobs` says nothing

    @property
    def gpu_nodes(self) -> list[SlurmNodeMetric]:
        return [n for n in self.nodes if n.total_gpus > 0]

    @property
    def total_gpus(self) -> int:
        return sum(n.total_gpus for n in self.gpu_nodes)

    @property
    def allocated_gpus(self) -> int:
        return sum(n.allocated_gpus for n in self.gpu_nodes)

    @property
    def free_gpus(self) -> int:
        return sum(n.free_gpus for n in self.gpu_nodes)

    @property
    def allocation_percent(self) -> float:
        if self.total_gpus <= 0:
            return 0
        return min(100.0, (self.allocated_gpus / self.total_gpus) * 100.0)

    @property
    def free_gpu_nodes(self) -> list[SlurmNodeMetric]:
        return [n for n in self.gpu_nodes if n.has_free_gpus]

    @property
    def running_jobs(self) -> list[SlurmJobMetric]:
        return [j for j in self.jobs if j.state.is_running]

    @property
    def pending_jobs(self) -> list[SlurmJobMetric]:
        return [j for j in self.jobs if j.state.is_pending]

    @property
    def my_jobs(self) -> list[SlurmJobMetric]:
        return [j for j in self.jobs if j.is_owned_by(self.current_user)]

    @property
    def my_running_jobs(self) -> list[SlurmJobMetric]:
        return [j for j in self.running_jobs if j.is_owned_by(self.current_user)]

    @property
    def user_summaries(self) -> list[SlurmUserUsage]:
        grouped: dict[str, list[SlurmJobMetric]] = {}
        for job in self.jobs:
            grouped.setdefault(job.user, []).append(job)
        summaries = []
        for user, items in grouped.items():
            running = [j for j in items if j.state.is_running]
            pending = [j for j in items if j.state.is_pending]
            summaries.append(SlurmUserUsage(
                user=user,
                running_gpus=sum(j.gpu_count for j in running),
                pending_gpus=sum(j.gpu_count for j in pending),
                running_jobs=len(running),
                pending_jobs=len(pending),
            ))
        summaries.sort(key=lambda s: (-s.running_gpus, -s.pending_gpus, s.user))
        return summaries

    def running_jobs_on_node(self, node_name: str) -> list[SlurmJobMetric]:
        return [j for j in self.running_jobs if node_name in j.expanded_nodes]


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

def _natural_key(s: str) -> list:
    """localizedStandardCompare equivalent: numeric-aware ascending sort."""
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


class SlurmParser:
    def parse(
        self,
        current_user: Optional[str],
        scontrol_node_lines: list[str],
        sinfo_node_fallback_lines: list[str],
        partition_lines: list[str],
        jobs_v2_lines: list[str],
        jobs_v1_lines: list[str],
    ) -> SlurmClusterSnapshot:
        if scontrol_node_lines:
            nodes = [n for n in (self._parse_scontrol_node_line(l) for l in scontrol_node_lines) if n]
        else:
            nodes = self._parse_sinfo_node_fallback(sinfo_node_fallback_lines)

        if jobs_v2_lines:
            jobs = [j for j in (self._parse_job_v2_line(l) for l in jobs_v2_lines) if j]
        else:
            jobs = [j for j in (self._parse_job_v1_line(l) for l in jobs_v1_lines) if j]

        # sinfo fallback lacks allocated GPU counts -> infer from running jobs.
        # Some clusters (e.g. Slurm 26.05 tracking GPUs only via Gres=) expose NO
        # gres in CfgTRES/AllocTRES/GresUsed even through scontrol; node-level
        # allocation must then be inferred from running jobs as well.
        if jobs and any(n.total_gpus > 0 for n in nodes):
            no_alloc_signal = all(n.allocated_gpus == 0 for n in nodes if n.total_gpus > 0)
            if not scontrol_node_lines or no_alloc_signal:
                nodes = self._enrich_fallback_nodes_with_jobs(nodes, jobs)

        nodes.sort(key=lambda n: (0 if n.total_gpus > 0 else 1, _natural_key(n.name)))

        partitions = self._build_partition_summaries(partition_lines, nodes)

        def job_sort_key(j: SlurmJobMetric):
            mine = j.is_owned_by(current_user)
            return (
                0 if mine else 1,
                0 if j.state.is_running else 1,
                -j.gpu_count,
                _natural_key(j.job_id),
            )

        sorted_jobs = sorted(jobs, key=job_sort_key)

        return SlurmClusterSnapshot(
            current_user=current_user,
            nodes=nodes,
            partitions=partitions,
            jobs=sorted_jobs,
        )

    # -- scontrol show node -o ------------------------------------------

    def _parse_scontrol_node_line(self, line: str) -> Optional[SlurmNodeMetric]:
        kv = parse_key_value_pairs(line)
        name = kv.get("NodeName")
        if not name:
            return None

        raw_state = kv.get("State") or "UNKNOWN"
        state_category = _classify_node_state(raw_state)

        partitions = [p.strip().replace("*", "") for p in (kv.get("Partitions") or "").split(",")]
        partitions = [p for p in partitions if p]

        cpus_allocated = _to_int(kv.get("CPUAlloc"), 0)
        cpus_total = _to_int(kv.get("CPUTot"), 0)
        cpu_load: Optional[float] = None
        if kv.get("CPULoad"):
            try:
                cpu_load = float(kv["CPULoad"])
            except ValueError:
                pass
        mem_alloc = _to_int(kv.get("AllocMem"), 0)
        mem_total = _to_int(kv.get("RealMemory"), 0)
        reason: Optional[str] = None
        r = kv.get("Reason")
        if r and r not in ("(null)", "none"):
            reason = r

        cfg_tres = parse_tres_gpus(kv.get("CfgTRES") or "")
        gres_total = parse_gres_gpus(kv.get("Gres") or "")
        alloc_tres = parse_tres_gpus(kv.get("AllocTRES") or "")
        gres_used = parse_gres_gpus(kv.get("GresUsed") or "")

        total_by_type: dict[str, int] = (
            cfg_tres.typed if cfg_tres.typed
            else (gres_total.typed if gres_total.typed else {})
        )
        total_count = max(cfg_tres.total, gres_total.total)

        alloc_by_type: dict[str, int] = alloc_tres.typed if alloc_tres.typed else gres_used.typed
        alloc_count = min(total_count, max(alloc_tres.total, gres_used.total))

        breakdown: list[SlurmGPUTypeCount]
        primary_gpu_type: str
        if total_by_type:
            breakdown = []
            for raw_type in sorted(total_by_type.keys()):
                clean = format_gpu_type(raw_type)
                tot = total_by_type.get(raw_type, 0)
                alloc = min(tot, alloc_by_type.get(raw_type, alloc_count if len(total_by_type) == 1 else 0))
                breakdown.append(SlurmGPUTypeCount(type=clean, total=tot, allocated=alloc))
            primary_gpu_type = " + ".join(b.type for b in breakdown)
        elif total_count > 0:
            breakdown = [SlurmGPUTypeCount(type="GPU", total=total_count, allocated=alloc_count)]
            primary_gpu_type = "GPU"
        else:
            breakdown = []
            primary_gpu_type = "无 GPU"

        return SlurmNodeMetric(
            name=name,
            partitions=partitions,
            raw_state=raw_state,
            state_category=state_category,
            reason=reason,
            gpu_type=primary_gpu_type,
            total_gpus=total_count,
            allocated_gpus=alloc_count,
            gpu_breakdown=breakdown,
            cpus_allocated=cpus_allocated,
            cpus_total=cpus_total,
            cpu_load=cpu_load,
            memory_allocated_mib=mem_alloc,
            memory_total_mib=mem_total,
        )

    # -- sinfo fallback ("%N|%P|%T|%G|%C|%m|%O") -------------------------

    def _parse_sinfo_node_fallback(self, lines: list[str]) -> list[SlurmNodeMetric]:
        node_map: dict[str, SlurmNodeMetric] = {}
        part_map: dict[str, set[str]] = {}

        for line in lines:
            cols = [c.strip() for c in line.split("|")]
            if len(cols) < 6:
                continue
            name = cols[0]
            if not name:
                continue

            part = cols[1].replace("*", "")
            if part:
                part_map.setdefault(name, set()).add(part)

            if name in node_map:
                continue

            raw_state = cols[2]
            gres = parse_gres_gpus(cols[3])
            cpu_parts = cols[4].split("/")  # A/I/O/T
            cpus_alloc = _to_int(cpu_parts[0], 0) if len(cpu_parts) >= 4 else 0
            cpus_tot = _to_int(cpu_parts[3], 0) if len(cpu_parts) >= 4 else 0
            mem_tot = _to_int(cols[5], 0)
            load: Optional[float] = None
            if len(cols) >= 7:
                try:
                    load = float(cols[6])
                except ValueError:
                    pass

            if gres.typed:
                primary_type = format_gpu_type(sorted(gres.typed.keys())[0])
            elif gres.total > 0:
                primary_type = "GPU"
            else:
                primary_type = "无 GPU"

            node_map[name] = SlurmNodeMetric(
                name=name,
                partitions=[],
                raw_state=raw_state,
                state_category=_classify_node_state(raw_state),
                gpu_type=primary_type,
                total_gpus=gres.total,
                allocated_gpus=0,
                gpu_breakdown=[
                    SlurmGPUTypeCount(type=format_gpu_type(t), total=count, allocated=0)
                    for t, count in sorted(gres.typed.items())
                ],
                cpus_allocated=cpus_alloc,
                cpus_total=cpus_tot,
                cpu_load=load,
                memory_allocated_mib=0,
                memory_total_mib=mem_tot,
            )

        return [
            SlurmNodeMetric(
                name=n.name,
                partitions=sorted(part_map.get(n.name, set())),
                raw_state=n.raw_state,
                state_category=n.state_category,
                reason=n.reason,
                gpu_type=n.gpu_type,
                total_gpus=n.total_gpus,
                allocated_gpus=n.allocated_gpus,
                gpu_breakdown=n.gpu_breakdown,
                cpus_allocated=n.cpus_allocated,
                cpus_total=n.cpus_total,
                cpu_load=n.cpu_load,
                memory_allocated_mib=n.memory_allocated_mib,
                memory_total_mib=n.memory_total_mib,
            )
            for n in node_map.values()
        ]

    def _enrich_fallback_nodes_with_jobs(
        self,
        nodes: list[SlurmNodeMetric],
        jobs: list[SlurmJobMetric],
    ) -> list[SlurmNodeMetric]:
        alloc_per_node: dict[str, int] = {}
        for job in jobs:
            if job.state.is_running and job.gpu_count > 0:
                node_count = max(1, len(job.expanded_nodes))
                per_node = max(1, job.gpu_count // node_count)
                for node_name in job.expanded_nodes:
                    alloc_per_node[node_name] = alloc_per_node.get(node_name, 0) + per_node
        enriched: list[SlurmNodeMetric] = []
        for node in nodes:
            base = alloc_per_node.get(node.name)
            if base is None:
                base = node.total_gpus if node.state_category is SlurmNodeStateCategory.allocated else 0
            inferred = min(node.total_gpus, base)
            node.allocated_gpus = inferred
            enriched.append(node)
        return enriched

    # -- squeue job parsers ----------------------------------------------

    def _parse_job_v2_line(self, line: str) -> Optional[SlurmJobMetric]:
        # JobID|UserName|Partition|State|TimeUsed|TimeLimit|NodeList|Reason|tres-alloc|tres-per-node|tres-per-job|NumNodes|NumCPUs|Name
        cols = [c.strip() for c in line.split("|", 13)]
        if len(cols) < 14 or not cols[0]:
            return None

        job_id = cols[0]
        user = cols[1]
        partition = cols[2]
        raw_state = cols[3]
        elapsed = cols[4]
        time_limit = cols[5]
        node_list_raw = cols[6]
        reason = cols[7]
        tres_alloc = cols[8]
        tres_per_node = cols[9]
        tres_per_job = cols[10]
        num_nodes = max(1, _to_int(cols[11], 1))
        num_cpus = _to_int(cols[12], 0)
        name = cols[13]

        expanded = expand_node_list(node_list_raw)
        state = _classify_job_state(raw_state)

        alloc_parsed = parse_tres_gpus(tres_alloc)
        per_node_parsed = parse_job_tres_spec(tres_per_node)
        per_job_parsed = parse_job_tres_spec(tres_per_job)

        if alloc_parsed.total > 0:
            gpu_count = alloc_parsed.total
            typed = sorted(alloc_parsed.typed.keys())
            gpu_type_raw = typed[0] if typed else None
        elif per_job_parsed.total > 0:
            gpu_count = per_job_parsed.total
            gpu_type_raw = per_job_parsed.type
        elif per_node_parsed.total > 0:
            gpu_count = per_node_parsed.total * max(num_nodes, len(expanded))
            gpu_type_raw = per_node_parsed.type
        else:
            gpu_count = 0
            gpu_type_raw = None

        return SlurmJobMetric(
            job_id=job_id,
            user=user,
            name=name if name else job_id,
            partition=partition,
            raw_state=raw_state,
            state=state,
            elapsed_time=elapsed,
            time_limit=time_limit,
            node_list_raw=node_list_raw,
            expanded_nodes=expanded,
            reason=_clean_reason(reason),
            gpu_count=gpu_count,
            gpu_type=format_gpu_type(gpu_type_raw) if gpu_type_raw else None,
            num_nodes=num_nodes,
            num_cpus=num_cpus,
        )

    def _parse_job_v1_line(self, line: str) -> Optional[SlurmJobMetric]:
        # Fallback: %i|%u|%P|%T|%M|%l|%N|%R|%b|%D|%C|%j
        cols = [c.strip() for c in line.split("|", 11)]
        if len(cols) < 12 or not cols[0]:
            return None

        job_id = cols[0]
        user = cols[1]
        partition = cols[2]
        raw_state = cols[3]
        elapsed = cols[4]
        time_limit = cols[5]
        node_list_raw = cols[6]
        reason = cols[7]
        tres_per_node = cols[8]
        num_nodes = max(1, _to_int(cols[9], 1))
        num_cpus = _to_int(cols[10], 0)
        name = cols[11]

        expanded = expand_node_list(node_list_raw)
        per_node_parsed = parse_job_tres_spec(tres_per_node)
        gpu_count = per_node_parsed.total * max(num_nodes, len(expanded))

        return SlurmJobMetric(
            job_id=job_id,
            user=user,
            name=name if name else job_id,
            partition=partition,
            raw_state=raw_state,
            state=_classify_job_state(raw_state),
            elapsed_time=elapsed,
            time_limit=time_limit,
            node_list_raw=node_list_raw,
            expanded_nodes=expanded,
            reason=_clean_reason(reason),
            gpu_count=gpu_count,
            gpu_type=format_gpu_type(per_node_parsed.type) if per_node_parsed.type else None,
            num_nodes=num_nodes,
            num_cpus=num_cpus,
        )

    # -- partition aggregation -------------------------------------------

    def _build_partition_summaries(
        self,
        partition_lines: list[str],
        nodes: list[SlurmNodeMetric],
    ) -> list[SlurmPartitionSummary]:
        meta_map: dict[str, tuple[bool, str, Optional[str]]] = {}
        for line in partition_lines:
            cols = [c.strip() for c in line.split("|")]
            if len(cols) < 2 or not cols[0]:
                continue
            raw_name = cols[0]
            is_default = raw_name.endswith("*")
            clean_name = raw_name.replace("*", "")
            avail = cols[1]
            limit = cols[2] if (len(cols) >= 3 and cols[2]) else None
            meta_map[clean_name] = (is_default, avail, limit)

        nodes_by_part: dict[str, list[SlurmNodeMetric]] = {}
        for node in nodes:
            for part in node.partitions:
                nodes_by_part.setdefault(part, []).append(node)

        all_names = set(meta_map.keys()) | set(nodes_by_part.keys())
        summaries = []
        for name in all_names:
            part_nodes = nodes_by_part.get(name, [])
            meta = meta_map.get(name)
            gpu_nodes = [n for n in part_nodes if n.total_gpus > 0]
            gpu_types = sorted({t.type for n in gpu_nodes for t in n.gpu_breakdown})
            summaries.append(SlurmPartitionSummary(
                name=name,
                is_default=meta[0] if meta else False,
                availability=meta[1] if meta else "up",
                time_limit=meta[2] if meta else None,
                total_nodes=len(part_nodes),
                available_nodes=sum(1 for n in part_nodes if n.state_category.is_schedulable),
                total_gpus=sum(n.total_gpus for n in gpu_nodes),
                allocated_gpus=sum(n.allocated_gpus for n in gpu_nodes),
                free_gpus=sum(n.free_gpus for n in gpu_nodes),
                gpu_types=gpu_types,
            ))
        summaries.sort(key=lambda s: (-s.total_gpus, not s.is_default, s.name))
        return summaries


# ---------------------------------------------------------------------------
# Hostlist expansion: `gpu-[01-03,05],a100-02`
# ---------------------------------------------------------------------------

def expand_node_list(raw: str, limit: int = 512) -> list[str]:
    trimmed = (raw or "").strip()
    if (
        not trimmed
        or trimmed == "N/A"
        or trimmed == "(null)"
        or trimmed.startswith("(")
    ):
        return []

    groups: list[str] = []
    current = ""
    bracket_depth = 0
    for ch in trimmed:
        if ch == "[":
            bracket_depth += 1
            current += ch
        elif ch == "]":
            bracket_depth = max(0, bracket_depth - 1)
            current += ch
        elif ch == "," and bracket_depth == 0:
            if current:
                groups.append(current)
                current = ""
        else:
            current += ch
    if current:
        groups.append(current)

    expanded: list[str] = []
    for group in groups:
        if len(expanded) >= limit:
            break
        _expand_single_group(group, expanded, limit)
    return expanded


def _expand_single_group(token: str, out: list[str], limit: int) -> None:
    open_idx = token.find("[")
    if open_idx == -1:
        out.append(token)
        return
    close_idx = token.find("]", open_idx)
    if close_idx == -1:
        out.append(token)
        return

    prefix = token[:open_idx]
    range_body = token[open_idx + 1:close_idx]
    suffix = token[close_idx + 1:]

    for part in range_body.split(","):
        if len(out) >= limit:
            return
        item = part
        dash_idx = item.find("-")
        if dash_idx != -1:
            start_str = item[:dash_idx]
            end_str = item[dash_idx + 1:]
            try:
                start, end = int(start_str), int(end_str)
            except ValueError:
                pass
            else:
                if start <= end:
                    pad_width = len(start_str) if start_str.startswith("0") else 0
                    for num in range(start, end + 1):
                        if len(out) >= limit:
                            return
                        formatted = f"{num:0{pad_width}d}" if pad_width > 0 else str(num)
                        combined = f"{prefix}{formatted}{suffix}"
                        if "[" in combined:
                            _expand_single_group(combined, out, limit)
                        else:
                            out.append(combined)
                    continue
        combined = f"{prefix}{item}{suffix}"
        if "[" in combined:
            _expand_single_group(combined, out, limit)
        else:
            out.append(combined)


# ---------------------------------------------------------------------------
# Key-Value / GRES / TRES helpers
# ---------------------------------------------------------------------------

def parse_key_value_pairs(line: str) -> dict[str, str]:
    """scontrol -o tokens: `Key=Value` with multi-word values kept intact."""
    result: dict[str, str] = {}
    current_key: Optional[str] = None
    current_val = ""

    for raw_token in line.split():
        token = raw_token
        eq_idx = token.find("=")
        if eq_idx != -1:
            candidate_key = token[:eq_idx]
            if candidate_key and _KEY_RE.match(candidate_key):
                if current_key is not None:
                    result[current_key] = current_val
                current_key = candidate_key
                current_val = token[eq_idx + 1:]
                continue
        if current_key is not None:
            current_val += ("" if not current_val else " ") + token
    if current_key is not None:
        result[current_key] = current_val
    return result


class _TresResult:
    __slots__ = ("total", "typed")

    def __init__(self, total: int, typed: dict[str, int]):
        self.total = total
        self.typed = typed


def parse_tres_gpus(tres: str) -> _TresResult:
    """`cpu=64,mem=256G,gres/gpu=4,gres/gpu:a100=4`"""
    if not tres or tres in ("(null)", "N/A"):
        return _TresResult(0, {})
    generic_total = 0
    typed: dict[str, int] = {}

    for entry in tres.split(","):
        pair = entry.split("=", 1)
        if len(pair) != 2:
            continue
        key = pair[0].strip().lower()
        count_str = pair[1].strip()
        try:
            count = int(count_str)
        except ValueError:
            continue
        if count <= 0:
            continue
        if key == "gres/gpu":
            generic_total = max(generic_total, count)
        elif key.startswith("gres/gpu:"):
            gpu_type = key[len("gres/gpu:"):]
            if gpu_type:
                typed[gpu_type] = typed.get(gpu_type, 0) + count

    typed_sum = sum(typed.values())
    return _TresResult(max(generic_total, typed_sum), typed)


def parse_gres_gpus(gres: str) -> _TresResult:
    """`gpu:a100:8(S:0-1)`, `gpu:8`, `gpu:h100:4(IDX:0-3),gpu:a100:2(IDX:4-5)`"""
    if not gres or gres in ("(null)", "N/A"):
        return _TresResult(0, {})
    total = 0
    typed: dict[str, int] = {}

    for raw_item in gres.split(","):
        item = raw_item.strip()
        paren = item.find("(")
        if paren != -1:
            item = item[:paren]
        parts = item.split(":")
        if not parts:
            continue
        head = parts[0].lower()
        if head != "gpu":
            continue
        if len(parts) == 2:
            count = _to_int(parts[1], None)
            if count is not None:
                total += count
        elif len(parts) >= 3:
            count = _to_int(parts[-1], None)
            if count is not None:
                type_name = ":".join(parts[1:-1]).lower()
                typed[type_name] = typed.get(type_name, 0) + count
                total += count
        elif len(parts) == 1:
            total += 1

    return _TresResult(total, typed)


class _TresSpec:
    __slots__ = ("total", "type")

    def __init__(self, total: int, type: Optional[str]):
        self.total = total
        self.type = type


def parse_job_tres_spec(spec: str) -> _TresSpec:
    """squeue tres-per-node / tres-per-job: `gres/gpu:a100:4`, `gres:gpu:2`, `gpu:h100:8`."""
    trimmed = (spec or "").strip()
    if not trimmed or trimmed in ("N/A", "(null)"):
        return _TresSpec(0, None)

    total = 0
    found_type: Optional[str] = None

    for raw_item in trimmed.split(","):
        item = raw_item.strip()
        paren = item.find("(")
        if paren != -1:
            item = item[:paren]
        lower = item.lower()
        if "gpu" in lower:
            eq_idx = item.find("=")
            if eq_idx != -1:
                lhs = item[:eq_idx].lower()
                rhs = item[eq_idx + 1:]
                n = _to_int(rhs, None)
                if n is not None:
                    total += n
                    colon = lhs.rfind(":")
                    if colon != -1:
                        t = lhs[colon + 1:]
                        if t and t != "gpu":
                            found_type = t
                continue

            normalized = _replace_ci(item, "gres/gpu", "gpu")
            # both `gres/gpu:type` and `gres:gpu:type` normalize to `gpu:type`
            upper_normalized = _replace_ci(normalized, "gres:gpu", "gpu")
            parts = upper_normalized.split(":")
            if not parts or parts[0].lower() != "gpu":
                continue
            if len(parts) == 2:
                n = _to_int(parts[1], None)
                if n is not None:
                    total += n
            elif len(parts) >= 3:
                n = _to_int(parts[-1], None)
                if n is not None:
                    total += n
                    t = ":".join(parts[1:-1])
                    if t:
                        found_type = t
            elif len(parts) == 1:
                total += 1
    return _TresSpec(total, found_type)


def _replace_ci(text: str, old: str, new: str) -> str:
    idx = 0
    out = []
    low = text.lower()
    old_low = old.lower()
    while True:
        found = low.find(old_low, idx)
        if found == -1:
            out.append(text[idx:])
            break
        out.append(text[idx:found])
        out.append(new)
        idx = found + len(old)
    return "".join(out)


def _classify_node_state(raw: str) -> SlurmNodeStateCategory:
    upper = raw.upper()
    # Trailing "*": the node is not responding and gets no new work.
    if upper.endswith("*"):
        return SlurmNodeStateCategory.down
    if any(s in upper for s in ("DOWN", "FAIL", "NOT_RESPONDING", "POWERED_DOWN")):
        return SlurmNodeStateCategory.down
    if any(s in upper for s in ("DRAIN", "MAINT", "RESERVED", "RESV")):
        return SlurmNodeStateCategory.draining
    if "IDLE" in upper:
        return SlurmNodeStateCategory.idle
    if "MIX" in upper:
        return SlurmNodeStateCategory.mixed
    if "ALLOC" in upper or "COMPLETING" in upper:
        return SlurmNodeStateCategory.allocated
    return SlurmNodeStateCategory.other


def _classify_job_state(raw: str) -> SlurmJobState:
    upper = raw.upper()
    if upper in ("R", "RUNNING"):
        return SlurmJobState.running
    if upper in ("PD", "PENDING", "CF", "CONFIGURING"):
        return SlurmJobState.pending
    if upper in ("CG", "COMPLETING"):
        return SlurmJobState.completing
    return SlurmJobState.other


def _clean_reason(raw: str) -> str:
    trimmed = (raw or "").strip()
    if trimmed in ("None", "(None)", "N/A"):
        return ""
    return trimmed


def format_gpu_type(raw: str) -> str:
    cleaned = (raw or "").strip()
    if not cleaned:
        return "GPU"
    cleaned = _replace_ci(cleaned, "nvidia_", "")
    cleaned = _replace_ci(cleaned, "geforce_", "")
    cleaned = _replace_ci(cleaned, "tesla_", "")
    cleaned = cleaned.replace("_", " ")
    return cleaned.upper()


def _to_int(raw: Optional[str], default):
    if raw is None:
        return default
    try:
        return int(raw.strip())
    except (ValueError, AttributeError):
        return default
