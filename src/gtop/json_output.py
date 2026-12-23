"""`--json` output of `probe` and `hosts`. The format is documented in README.md:
fields may be added, but existing ones keep their name, type and meaning
within one `schema` number."""
from __future__ import annotations

import json
from typing import Optional

from .models import (
    GPUMetric,
    HostPollSnapshot,
    HostRuleEvaluation,
    IdleThreshold,
    SSHHostConfig,
)
from .slurm import SlurmClusterSnapshot

SCHEMA = 1


def dumps(document: dict) -> str:
    return json.dumps(document, ensure_ascii=False, indent=2)


def hosts_document(entries: list[tuple[SSHHostConfig, HostRuleEvaluation]]) -> dict:
    return {
        "schema": SCHEMA,
        "hosts": [
            {
                "alias": host.alias,
                "hostname": host.host_name,
                "user": host.user,
                "port": host.port,
                "proxy_jump": host.proxy_jump,
                "group": evaluation.group,
                "monitored": evaluation.is_monitored,
                "source_file": host.source_file,
            }
            for host, evaluation in entries
        ],
    }


def probe_document(alias: str, snapshot: HostPollSnapshot, threshold: IdleThreshold) -> dict:
    return {
        "schema": SCHEMA,
        "alias": alias,
        "remote_hostname": snapshot.remote_hostname,
        "remote_user": snapshot.remote_username,
        "timestamp": round(snapshot.timestamp, 3),
        "latency_ms": snapshot.latency_ms,
        "gpus": [_gpu(gpu, threshold) for gpu in snapshot.gpus],
        "slurm": _slurm(snapshot.slurm),
    }


def _gpu(gpu: GPUMetric, threshold: IdleThreshold) -> dict:
    return {
        "index": gpu.index,
        "uuid": gpu.uuid,
        "name": gpu.name,
        "driver_version": gpu.driver_version,
        "idle": gpu.is_idle(threshold),
        "utilization_percent": gpu.gpu_utilization,
        "memory_used_mib": gpu.memory_used_mib,
        "memory_total_mib": gpu.memory_total_mib,
        "temperature_c": gpu.temperature_c,
        "power_draw_w": gpu.power_draw_w,
        "power_limit_w": gpu.power_limit_w,
        "fan_percent": gpu.fan_speed_percent,
        "pstate": gpu.pstate,
        "processes": [
            {
                "pid": p.pid,
                "type": p.type.value.lower(),
                "user": p.user,
                "command": p.display_name,
                "memory_used_mib": p.used_memory_mib,
                "elapsed": p.elapsed_time,
            }
            for p in gpu.processes
        ],
    }


def _slurm(slurm: Optional[SlurmClusterSnapshot]) -> Optional[dict]:
    if slurm is None:
        return None
    return {
        "nodes": [
            {
                "name": n.name,
                "partitions": n.partitions,
                "state": n.raw_state,
                "reason": n.reason,
                "gpu_type": n.gpu_type if n.total_gpus else None,
                "gpus_total": n.total_gpus,
                "gpus_allocated": n.allocated_gpus,
                "gpus_free": n.free_gpus,
            }
            for n in slurm.nodes
        ],
        "partitions": [
            {
                "name": p.name,
                "default": p.is_default,
                "available": p.availability,
                "time_limit": p.time_limit,
                "nodes": p.total_nodes,
                "gpus_total": p.total_gpus,
                "gpus_allocated": p.allocated_gpus,
                "gpus_free": p.free_gpus,
            }
            for p in slurm.partitions
        ],
        # null: squeue failed, which is not the same as an empty queue
        "jobs": [
            {
                "id": j.job_id,
                "user": j.user,
                "mine": j.is_owned_by(slurm.current_user),
                "name": j.name,
                "partition": j.partition,
                "state": j.raw_state,
                "gpus": j.gpu_count,
                "elapsed": j.elapsed_time,
                "time_limit": j.time_limit,
                "nodes": j.expanded_nodes,
                "reason": j.reason or None,
            }
            for j in slurm.jobs
        ] if slurm.jobs_ok else None,
    }
