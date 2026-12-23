"""Free-GPU watch and "my Slurm jobs" notices: pure decision logic, no I/O.

Shared rules with the macOS app (gtop-gui):

- A watch fires when at least N GPUs on one host are free in two consecutive
  successful samples of that host, once. A failed sample breaks the streak.
- "Free" is the app's own idle rule (`GPUMetric.is_idle` + `IdleThreshold`).
  On a Slurm cluster a "host" is one node and its schedulable free GPUs count.
- Job notices compare a cluster with its previous sample. The first sample
  after launch or reconnect is only the baseline, and a failed squeue says
  nothing about the jobs.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional, Union

from .models import GPUMetric, HostMonitorState, HostPollSnapshot, IdleThreshold
from .slurm import SlurmClusterSnapshot, SlurmJobMetric, SlurmNodeMetric

Sample = Union[HostPollSnapshot, HostMonitorState]


# ---------------------------------------------------------------------------
# Free GPU watch
# ---------------------------------------------------------------------------

def model_matches(name: str, wanted: str) -> bool:
    """Case- and separator-insensitive "contains", on whole numbers:
    `rtx4090` finds "NVIDIA GeForce RTX 4090", `a10` does not find an A100."""
    parts = re.findall(r"\d+|[^\W\d_]+", wanted.lower())
    if not parts:
        return not wanted.strip()
    pattern = r"[\W_]*".join(map(re.escape, parts))
    if parts[0].isdigit():
        pattern = r"(?<!\d)" + pattern
    if parts[-1].isdigit():
        pattern += r"(?!\d)"
    return re.search(pattern, name.lower()) is not None


@dataclass(frozen=True)
class GPUWatch:
    count: int = 1
    hosts: tuple[str, ...] = ()     # SSH aliases; empty = every monitored host
    model: str = ""                 # empty = any model


@dataclass
class FreeGPUs:
    """Free GPUs matching the model on one host, or on one node of a Slurm cluster."""
    alias: str
    free: int
    total: int
    indexes: list[int] = field(default_factory=list)    # direct hosts only
    node: Optional[SlurmNodeMetric] = None              # Slurm nodes only

    @property
    def place(self) -> str:
        return f"{self.alias} → {self.node.name}" if self.node else self.alias


@dataclass
class WatchHit:
    """What a finished watch found: `count` GPUs in one place."""
    count: int
    found: FreeGPUs

    @property
    def place(self) -> str:
        return self.found.place

    @property
    def cuda_visible_devices(self) -> Optional[str]:
        """None on Slurm nodes: there Slurm assigns the GPUs to the job."""
        if self.found.node is not None:
            return None
        return ",".join(str(i) for i in self.found.indexes[:self.count])

    @property
    def srun_command(self) -> Optional[str]:
        node = self.found.node
        return node.suggested_srun_command(gpu_count=self.count) if node else None


def _node_free_and_total(node: SlurmNodeMetric, model: str) -> tuple[int, int]:
    if not model:
        return node.free_gpus, node.total_gpus
    if len(node.gpu_breakdown) <= 1:
        return (node.free_gpus, node.total_gpus) if model_matches(node.gpu_type, model) else (0, 0)
    # Allocations Slurm did not attribute to a type may be on the wanted one.
    unattributed = max(0, node.allocated_gpus - sum(b.allocated for b in node.gpu_breakdown))
    wanted = [b for b in node.gpu_breakdown if model_matches(b.type, model)]
    free = max(0, sum(b.free for b in wanted) - unattributed)
    return min(free, node.free_gpus), sum(b.total for b in wanted)


def _idle_candidates(alias: str, gpus: list[GPUMetric], threshold: IdleThreshold, model: str) -> FreeGPUs:
    matching = [g for g in gpus if model_matches(g.name, model)]
    idle = [g.index for g in matching if g.is_idle(threshold)]
    return FreeGPUs(alias=alias, free=len(idle), total=len(matching), indexes=idle)


class FreeGPUWatcher:
    """Feeds on samples of any number of hosts until one of them satisfies the watch."""

    CONSECUTIVE_SAMPLES = 2

    def __init__(self, watch: GPUWatch):
        self.watch = watch
        self._streaks: dict[str, dict[str, int]] = {}       # alias -> place -> samples in a row
        self._last_idle: dict[str, list[int]] = {}
        self._slurm_aliases: set[str] = set()

    def covers(self, alias: str) -> bool:
        return not self.watch.hosts or alias in self.watch.hosts

    def is_confirming(self, alias: str) -> bool:
        """The last sample satisfied the watch; the next one decides."""
        return bool(self._streaks.get(alias))

    def sample_failed(self, alias: str) -> None:
        self._streaks.pop(alias, None)
        self._last_idle.pop(alias, None)

    def candidates(self, alias: str, sample: Sample, threshold: IdleThreshold) -> Optional[list[FreeGPUs]]:
        """Free GPUs per place, or None when the sample cannot tell."""
        slurm = sample.slurm
        if slurm is None and alias in self._slurm_aliases:
            return None     # Slurm did not answer: its GPUs may be allocated but still quiet
        if slurm is not None:
            self._slurm_aliases.add(alias)
            if not slurm.jobs_ok:
                return None     # allocations may only be visible through squeue
            if slurm.total_gpus > 0:
                result = []
                for node in slurm.gpu_nodes:
                    free, total = _node_free_and_total(node, self.watch.model)
                    if total:
                        result.append(FreeGPUs(alias=alias, free=free, total=total, node=node))
                return result
        return [_idle_candidates(alias, sample.gpus, threshold, self.watch.model)]

    def observe(self, alias: str, sample: Sample, threshold: IdleThreshold) -> Optional[WatchHit]:
        """Feed one successful sample; returns the hit when it completes the watch."""
        if not self.covers(alias):
            return None
        candidates = self.candidates(alias, sample, threshold)
        if candidates is None:
            self.sample_failed(alias)
            return None

        previous = self._streaks.get(alias, {})
        streaks = {
            c.place: previous.get(c.place, 0) + 1
            for c in candidates if c.free >= self.watch.count
        }
        self._streaks[alias] = streaks
        confirmed = [c for c in candidates if streaks.get(c.place, 0) >= self.CONSECUTIVE_SAMPLES]
        if confirmed:
            best = max(confirmed, key=lambda c: c.free)
            # GPUs that were idle in both samples are the safer pick.
            before = self._last_idle.get(alias, [])
            best.indexes.sort(key=lambda i: (i not in before, i))
            chosen = sorted(best.indexes[:self.watch.count])
            best.indexes = chosen + best.indexes[self.watch.count:]
            return WatchHit(count=self.watch.count, found=best)
        self._last_idle[alias] = [i for c in candidates for i in c.indexes]
        return None


# ---------------------------------------------------------------------------
# Slurm job notices
# ---------------------------------------------------------------------------

# squeue long and short names of states a job never leaves by itself.
_FINISHED_STATES = {
    "COMPLETED", "CD", "FAILED", "F", "CANCELLED", "CA", "TIMEOUT", "TO",
    "NODE_FAIL", "NF", "PREEMPTED", "PR", "BOOT_FAIL", "BF",
    "DEADLINE", "DL", "OUT_OF_MEMORY", "OOM", "REVOKED", "RV",
}


@dataclass
class JobChanges:
    started: list[SlurmJobMetric] = field(default_factory=list)
    ended: list[SlurmJobMetric] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.started or self.ended)


def _is_finished(job: SlurmJobMetric) -> bool:
    return job.raw_state.upper().rstrip("+") in _FINISHED_STATES


def _job_key(job: SlurmJobMetric) -> str:
    """Old squeue shows the waiting rest of an array as `12_[3-9]`, and the
    range shrinks as tasks start. Keep that one row under one key."""
    return job.job_id.split("[", 1)[0]


class SlurmJobTracker:
    def __init__(self) -> None:
        self._previous: dict[str, dict[str, SlurmJobMetric]] = {}

    def forget(self, alias: str) -> None:
        """Connection lost or host unselected: the next sample is a new baseline."""
        self._previous.pop(alias, None)

    def observe(self, alias: str, slurm: Optional[SlurmClusterSnapshot]) -> JobChanges:
        changes = JobChanges()
        if slurm is None or not slurm.jobs_ok or not slurm.current_user:
            return changes      # unknown, not "no jobs"
        current = {_job_key(j): j for j in slurm.my_jobs}
        previous = self._previous.get(alias)
        self._previous[alias] = current
        if previous is None:
            return changes

        for key, before in previous.items():
            now = current.get(key)
            if now is None:
                rest_of_array_started = key.endswith("_") and any(k.startswith(key) for k in current)
                if not _is_finished(before) and not rest_of_array_started:
                    changes.ended.append(before)
            elif _is_finished(now):
                if not _is_finished(before):
                    changes.ended.append(now)
            elif before.state.is_pending and now.state.is_running:
                changes.started.append(now)
        return changes
