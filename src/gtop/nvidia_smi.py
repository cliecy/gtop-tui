"""nvidia-smi probe scripts + output parser — port of GTopCore/NvidiaSMIParser.swift.

The two POSIX sh scripts run on the remote host over `ssh ... /bin/sh -s`;
their marker-delimited output is parsed here. A single probe round-trip
collects nvidia-smi metrics, compute/graphics processes, ps owner metadata,
and (when present) full Slurm cluster state.
"""
from __future__ import annotations

from typing import Optional

from .models import GPUMetric, GPUProcess, GPUProcessType
from .slurm import SlurmClusterSnapshot, SlurmParser


class NvidiaSMIParseError(Exception):
    """Mirrors the Swift error enum via `kind`."""

    NO_NVIDIA_SMI = "noNvidiaSMI"
    SMI_COMMAND_FAILED = "smiCommandFailed"
    EMPTY_OUTPUT = "emptyOutput"

    def __init__(self, kind: str, detail: str = ""):
        self.kind = kind
        self.detail = detail
        if kind == self.NO_NVIDIA_SMI:
            super().__init__("未检测到 nvidia-smi 或 Slurm 调度系统（主机可能无 GPU 且非 Slurm 登录节点）")
        elif kind == self.SMI_COMMAND_FAILED:
            super().__init__(f"nvidia-smi 执行失败：{detail}")
        else:
            super().__init__("远端未返回有效监控数据")

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, NvidiaSMIParseError)
            and other.kind == self.kind
            and other.detail == self.detail
        )

    def __hash__(self) -> int:
        return hash((self.kind, self.detail))


class NvidiaSMIParseResult:
    def __init__(
        self,
        remote_hostname: Optional[str],
        remote_username: Optional[str],
        gpus: list[GPUMetric],
        slurm: Optional[SlurmClusterSnapshot] = None,
    ):
        self.remote_hostname = remote_hostname
        self.remote_username = remote_username
        self.gpus = gpus
        self.slurm = slurm


# Focused `nvidia-smi` only probe (direct hosts and Slurm compute-node drill-downs).
NVIDIA_SMI_ONLY_PROBE_SCRIPT = r'''PATH="$PATH:/usr/local/nvidia/bin:/usr/bin:/bin"
if ! command -v nvidia-smi >/dev/null 2>&1; then
  echo "__GTOP_ERR__:NO_NVIDIA_SMI"
  exit 0
fi
echo "__GTOP_META__"
hostname 2>/dev/null || true
echo "__GTOP_USER__"
whoami 2>/dev/null || id -un 2>/dev/null || true
echo "__GTOP_GPUS__"
nvidia-smi --query-gpu=index,uuid,name,driver_version,utilization.gpu,utilization.memory,memory.used,memory.total,temperature.gpu,power.draw,power.limit,fan.speed,pstate --format=csv,noheader,nounits 2>&1
rc=$?
if [ $rc -ne 0 ]; then
  echo "__GTOP_SMI_RC__:$rc"
fi
echo "__GTOP_PROCS__"
C=$(nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_gpu_memory --format=csv,noheader,nounits 2>/dev/null || true)
[ -n "$C" ] && printf '%s\n' "$C"
echo "__GTOP_GPROCS__"
G=$(nvidia-smi --query-graphics-apps=gpu_uuid,pid,process_name,used_gpu_memory --format=csv,noheader,nounits 2>/dev/null || true)
[ -n "$G" ] && printf '%s\n' "$G"
echo "__GTOP_PS__"
PIDS=$(printf '%s\n%s\n' "$C" "$G" | awk -F',' 'NF>=2 {gsub(/ /, "", $2); if ($2 ~ /^[0-9]+$/) print $2}' | sort -u | tr '\n' ',' | sed 's/,$//')
if [ -n "$PIDS" ]; then
  ps -o pid=,user:32=,etime=,args= -p "$PIDS" 2>/dev/null || ps -o pid=,user=,args= -p "$PIDS" 2>/dev/null || true
fi
echo "__GTOP_END__"
'''

# Unified single-round-trip POSIX /bin/sh probe: auto-detects Slurm AND local GPUs.
REMOTE_PROBE_SCRIPT = r'''PATH="$PATH:/usr/local/nvidia/bin:/usr/local/bin:/usr/bin:/bin"
HAS_SMI=0
HAS_SLURM=0
command -v nvidia-smi >/dev/null 2>&1 && HAS_SMI=1
command -v sinfo >/dev/null 2>&1 && command -v squeue >/dev/null 2>&1 && HAS_SLURM=1
if [ $HAS_SMI -eq 0 ] && [ $HAS_SLURM -eq 0 ]; then
  echo "__GTOP_ERR__:NO_NVIDIA_SMI"
  exit 0
fi
echo "__GTOP_META__"
hostname 2>/dev/null || true
echo "__GTOP_USER__"
whoami 2>/dev/null || id -un 2>/dev/null || true
if [ $HAS_SLURM -eq 1 ]; then
  echo "__GTOP_SLURM_PRESENT__"
  echo "__GTOP_SLURM_PARTITIONS__"
  sinfo -h -o "%P|%a|%l" 2>/dev/null || true
  echo "__GTOP_SLURM_NODES__"
  SN=$(scontrol show node -o 2>/dev/null || true)
  if [ -n "$SN" ]; then
    printf '%s\n' "$SN"
  else
    echo "__GTOP_SLURM_SINFO__"
    sinfo -h -N -o "%N|%P|%T|%G|%C|%m|%O" 2>/dev/null || true
  fi
  echo "__GTOP_SLURM_JOBS_V2__"
  if ! squeue -h -O "JobID:|,UserName:|,Partition:|,State:|,TimeUsed:|,TimeLimit:|,NodeList:|,Reason:|,tres-alloc:|,tres-per-node:|,tres-per-job:|,NumNodes:|,NumCPUs:|,Name:" 2>/dev/null; then
    echo "__GTOP_SLURM_JOBS_V1__"
    squeue -h -o "%i|%u|%P|%T|%M|%l|%N|%R|%b|%D|%C|%j" 2>/dev/null || echo "__GTOP_SLURM_JOBS_FAILED__"
  fi
fi
if [ $HAS_SMI -eq 1 ]; then
  echo "__GTOP_GPUS__"
  nvidia-smi --query-gpu=index,uuid,name,driver_version,utilization.gpu,utilization.memory,memory.used,memory.total,temperature.gpu,power.draw,power.limit,fan.speed,pstate --format=csv,noheader,nounits 2>&1
  rc=$?
  if [ $rc -ne 0 ]; then
    echo "__GTOP_SMI_RC__:$rc"
  fi
  echo "__GTOP_PROCS__"
  C=$(nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_gpu_memory --format=csv,noheader,nounits 2>/dev/null || true)
  [ -n "$C" ] && printf '%s\n' "$C"
  echo "__GTOP_GPROCS__"
  G=$(nvidia-smi --query-graphics-apps=gpu_uuid,pid,process_name,used_gpu_memory --format=csv,noheader,nounits 2>/dev/null || true)
  [ -n "$G" ] && printf '%s\n' "$G"
  echo "__GTOP_PS__"
  PIDS=$(printf '%s\n%s\n' "$C" "$G" | awk -F',' 'NF>=2 {gsub(/ /, "", $2); if ($2 ~ /^[0-9]+$/) print $2}' | sort -u | tr '\n' ',' | sed 's/,$//')
  if [ -n "$PIDS" ]; then
    ps -o pid=,user:32=,etime=,args= -p "$PIDS" 2>/dev/null || ps -o pid=,user=,args= -p "$PIDS" 2>/dev/null || true
  fi
fi
echo "__GTOP_END__"
'''

_SECTION_MARKERS = {
    "__GTOP_META__": "meta",
    "__GTOP_USER__": "user",
    "__GTOP_SLURM_PARTITIONS__": "slurm_partitions",
    "__GTOP_SLURM_NODES__": "slurm_nodes",
    "__GTOP_SLURM_SINFO__": "slurm_sinfo",
    "__GTOP_SLURM_JOBS_V2__": "slurm_jobs_v2",
    "__GTOP_SLURM_JOBS_V1__": "slurm_jobs_v1",
    "__GTOP_GPUS__": "gpus",
    "__GTOP_PROCS__": "compute_procs",
    "__GTOP_GPROCS__": "graphics_procs",
    "__GTOP_PS__": "ps",
    "__GTOP_END__": "none",
}


class NvidiaSMIParser:
    def __init__(self) -> None:
        self._slurm_parser = SlurmParser()

    def parse(self, output: str) -> NvidiaSMIParseResult:
        section = "none"
        meta_lines: list[str] = []
        user_lines: list[str] = []
        gpu_lines: list[str] = []
        compute_proc_lines: list[str] = []
        graphics_proc_lines: list[str] = []
        ps_lines: list[str] = []
        slurm_present = False
        slurm_partition_lines: list[str] = []
        slurm_node_lines: list[str] = []
        slurm_sinfo_lines: list[str] = []
        slurm_jobs_v2_lines: list[str] = []
        slurm_jobs_v1_lines: list[str] = []
        slurm_jobs_ok = True
        smi_return_code: Optional[int] = None

        for raw_line in output.split("\n"):
            line = raw_line.rstrip("\r\n")
            trimmed = line.strip()

            if trimmed == "__GTOP_ERR__:NO_NVIDIA_SMI":
                raise NvidiaSMIParseError(NvidiaSMIParseError.NO_NVIDIA_SMI)
            if trimmed.startswith("__GTOP_SMI_RC__:"):
                code_str = trimmed[len("__GTOP_SMI_RC__:"):]
                try:
                    smi_return_code = int(code_str)
                except ValueError:
                    pass
                continue

            if trimmed == "__GTOP_SLURM_PRESENT__":
                slurm_present = True
                continue
            if trimmed == "__GTOP_SLURM_JOBS_FAILED__":
                slurm_jobs_ok = False
                continue
            if trimmed in _SECTION_MARKERS:
                section = _SECTION_MARKERS[trimmed]
                continue

            if not trimmed:
                continue
            if section == "meta":
                meta_lines.append(trimmed)
            elif section == "user":
                user_lines.append(trimmed)
            elif section == "slurm_partitions":
                slurm_partition_lines.append(trimmed)
            elif section == "slurm_nodes":
                slurm_node_lines.append(trimmed)
            elif section == "slurm_sinfo":
                slurm_sinfo_lines.append(trimmed)
            elif section == "slurm_jobs_v2":
                slurm_jobs_v2_lines.append(trimmed)
            elif section == "slurm_jobs_v1":
                slurm_jobs_v1_lines.append(trimmed)
            elif section == "gpus":
                gpu_lines.append(trimmed)
            elif section == "compute_procs":
                compute_proc_lines.append(trimmed)
            elif section == "graphics_procs":
                graphics_proc_lines.append(trimmed)
            elif section == "ps":
                ps_lines.append(line)

        remote_user = user_lines[0] if user_lines else None

        slurm_snapshot: Optional[SlurmClusterSnapshot] = None
        if slurm_present or slurm_node_lines or slurm_sinfo_lines:
            parsed_slurm = self._slurm_parser.parse(
                current_user=remote_user,
                scontrol_node_lines=slurm_node_lines,
                sinfo_node_fallback_lines=slurm_sinfo_lines,
                partition_lines=slurm_partition_lines,
                jobs_v2_lines=slurm_jobs_v2_lines,
                jobs_v1_lines=slurm_jobs_v1_lines,
            )
            # Treat as an active Slurm cluster if at least one node or partition came back
            if parsed_slurm.nodes or parsed_slurm.partitions:
                slurm_snapshot = parsed_slurm
                slurm_snapshot.jobs_ok = slurm_jobs_ok

        gpus: list[GPUMetric] = []
        smi_failed = (
            (smi_return_code is not None and smi_return_code != 0)
            or (gpu_lines and "nvidia-smi has failed" in gpu_lines[0].lower())
            or (gpu_lines and "failed to initialize nvml" in gpu_lines[0].lower())
        )

        if not smi_failed and gpu_lines:
            ps_map = _parse_ps_lines(ps_lines)
            uuid_to_index: dict[str, int] = {}

            for line in gpu_lines:
                gpu = _parse_gpu_line(line)
                if gpu is not None:
                    uuid_to_index[gpu.uuid] = gpu.index
                    gpus.append(gpu)

            procs_by_uuid: dict[str, list[GPUProcess]] = {}
            for line in compute_proc_lines:
                proc = _parse_process_line(line, GPUProcessType.compute, uuid_to_index, ps_map)
                if proc is not None:
                    procs_by_uuid.setdefault(proc.gpu_uuid, []).append(proc)
            for line in graphics_proc_lines:
                proc = _parse_process_line(line, GPUProcessType.graphics, uuid_to_index, ps_map)
                if proc is not None:
                    existing = procs_by_uuid.get(proc.gpu_uuid, [])
                    if not any(p.pid == proc.pid and p.type is GPUProcessType.graphics for p in existing):
                        procs_by_uuid.setdefault(proc.gpu_uuid, []).append(proc)

            for gpu in gpus:
                gpu.processes = sorted(
                    procs_by_uuid.get(gpu.uuid, []),
                    key=lambda p: (p.used_memory_mib if p.used_memory_mib is not None else 0),
                    reverse=True,
                )
            gpus.sort(key=lambda g: g.index)

        # A valid Slurm cluster (e.g. login node without local GPUs) succeeds cleanly.
        if slurm_snapshot is not None:
            return NvidiaSMIParseResult(
                remote_hostname=meta_lines[0] if meta_lines else None,
                remote_username=remote_user,
                gpus=gpus,
                slurm=slurm_snapshot,
            )

        if smi_return_code is not None and smi_return_code != 0:
            detail = " ".join(gpu_lines).strip()
            if "no devices were found" in detail.lower():
                raise NvidiaSMIParseError(NvidiaSMIParseError.NO_NVIDIA_SMI)
            raise NvidiaSMIParseError(
                NvidiaSMIParseError.SMI_COMMAND_FAILED,
                detail if detail else f"exit code {smi_return_code}",
            )

        if not gpu_lines:
            raise NvidiaSMIParseError(NvidiaSMIParseError.EMPTY_OUTPUT)

        if smi_failed and gpu_lines:
            raise NvidiaSMIParseError(NvidiaSMIParseError.SMI_COMMAND_FAILED, gpu_lines[0])

        if not gpus:
            fallback = " ".join(gpu_lines[:2])
            raise NvidiaSMIParseError(NvidiaSMIParseError.SMI_COMMAND_FAILED, fallback)

        return NvidiaSMIParseResult(
            remote_hostname=meta_lines[0] if meta_lines else None,
            remote_username=remote_user,
            gpus=gpus,
            slurm=None,
        )


# ---------------------------------------------------------------------------
# Line parsers
# ---------------------------------------------------------------------------

def _parse_optional_double(raw: str) -> Optional[float]:
    trimmed = raw.strip()
    if (
        not trimmed
        or trimmed.startswith("[")
        or trimmed.upper() == "N/A"
    ):
        return None
    try:
        return float(trimmed)
    except ValueError:
        return None


def _parse_optional_string(raw: str) -> Optional[str]:
    trimmed = raw.strip()
    if not trimmed or trimmed.startswith("[") or trimmed.upper() == "N/A":
        return None
    return trimmed


def _parse_gpu_line(line: str) -> Optional[GPUMetric]:
    cols = [c.strip() for c in line.split(",")]
    if len(cols) < 13:
        return None
    try:
        idx = int(cols[0])
    except ValueError:
        return None
    return GPUMetric(
        index=idx,
        uuid=cols[1],
        name=cols[2],
        driver_version=cols[3],
        gpu_utilization=_parse_optional_double(cols[4]),
        memory_utilization=_parse_optional_double(cols[5]),
        memory_used_mib=_parse_optional_double(cols[6]),
        memory_total_mib=_parse_optional_double(cols[7]),
        temperature_c=_parse_optional_double(cols[8]),
        power_draw_w=_parse_optional_double(cols[9]),
        power_limit_w=_parse_optional_double(cols[10]),
        fan_speed_percent=_parse_optional_double(cols[11]),
        pstate=_parse_optional_string(cols[12]),
    )


def _parse_process_line(
    line: str,
    proc_type: GPUProcessType,
    uuid_to_index: dict[str, int],
    ps_map: dict[int, "_PSInfo"],
) -> Optional[GPUProcess]:
    raw_cols = [c.strip() for c in line.split(",")]
    if len(raw_cols) < 4:
        return None
    uuid = raw_cols[0]
    try:
        pid = int(raw_cols[1])
    except ValueError:
        return None
    mem_mib = _parse_optional_double(raw_cols[-1])
    proc_name = ", ".join(raw_cols[2:-1])

    ps = ps_map.get(pid)
    gpu_idx = uuid_to_index.get(uuid, -1)

    return GPUProcess(
        gpu_uuid=uuid,
        gpu_index=gpu_idx,
        pid=pid,
        type=proc_type,
        user=ps.user if ps else "unknown",
        process_name=proc_name,
        command_line=ps.command_line if ps else proc_name,
        used_memory_mib=mem_mib,
        elapsed_time=ps.elapsed if ps else None,
    )


class _PSInfo:
    __slots__ = ("user", "elapsed", "command_line")

    def __init__(self, user: str, elapsed: Optional[str], command_line: str):
        self.user = user
        self.elapsed = elapsed
        self.command_line = command_line


def _looks_like_elapsed_time(token: str) -> bool:
    if ":" not in token:
        return False
    return all(ch.isdigit() or ch in ":-" for ch in token)


def _split_leading_fields(text: str, count: int) -> list[str]:
    fields: list[str] = []
    idx = 0

    while len(fields) < count - 1 and idx < len(text):
        while idx < len(text) and text[idx].isspace():
            idx += 1
        start = idx
        while idx < len(text) and not text[idx].isspace():
            idx += 1
        if start < idx:
            fields.append(text[start:idx])

    while idx < len(text) and text[idx].isspace():
        idx += 1
    if idx < len(text):
        fields.append(text[idx:])
    return fields


def _parse_ps_lines(lines: list[str]) -> dict[int, _PSInfo]:
    result: dict[int, _PSInfo] = {}
    for line in lines:
        trimmed = line.strip()
        if not trimmed:
            continue
        parts = _split_leading_fields(trimmed, 3)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        user = parts[1]
        rest = parts[2]
        rest_parts = _split_leading_fields(rest, 2)
        if len(rest_parts) == 2 and _looks_like_elapsed_time(rest_parts[0]):
            result[pid] = _PSInfo(user, rest_parts[0], rest_parts[1])
        else:
            result[pid] = _PSInfo(user, None, rest)
    return result
