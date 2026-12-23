"""Cluster monitor store — asyncio port of GTopCore/ClusterMonitorStore.swift.

Single source of orchestration: reload ~/.ssh/config (with mtime hot reload),
evaluate filter rules, poll monitored hosts concurrently over ControlMaster
SSH (max one probe in flight per host), keep per-GPU + per-host history, and
expose the same computed views as the macOS app.
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Callable, Optional

from .filters import FilterRuleEngine
from .models import (
    AppSettings,
    GPUSamplePoint,
    GroupSummary,
    HostConnectionStatus,
    HostMonitorState,
    ManualHostOverride,
    SSHHostConfig,
)
from .nvidia_smi import NvidiaSMIParseError
from .settings_store import SettingsStore
from .slurm import SlurmClusterSnapshot, SlurmLiveNodeSnapshot, SlurmNodeMetric
from .ssh_client import SSHClient
from .ssh_config import SSHConfigParser, expand_tilde
from .watch import FreeGPUWatcher, GPUWatch, JobChanges, SlurmJobTracker, WatchHit


class ClusterMonitorStore:
    MAX_CONCURRENCY = 16

    def __init__(
        self,
        settings_store: SettingsStore | None = None,
        ssh_client: SSHClient | None = None,
        on_change: Optional[Callable[[], None]] = None,
    ):
        self.settings_store = settings_store or SettingsStore()
        self.settings: AppSettings = self.settings_store.load()
        self.ssh_client = ssh_client or SSHClient()
        self.on_change = on_change
        self.on_gpu_watch_hit: Optional[Callable[[WatchHit], None]] = None
        self.on_job_changes: Optional[Callable[[str, JobChanges], None]] = None

        self._gpu_watcher: Optional[FreeGPUWatcher] = None
        self._job_tracker = SlurmJobTracker()

        self.ssh_config_parser = SSHConfigParser()
        self.rule_engine = FilterRuleEngine()

        self.all_hosts: list[SSHHostConfig] = []
        self.host_states: dict[str, HostMonitorState] = {}
        self.is_paused = False
        self.is_refreshing_all = False
        self.config_error: Optional[str] = None
        self.last_config_reload: Optional[float] = None

        self._poll_task: Optional[asyncio.Task] = None
        self._side_tasks: set[asyncio.Task] = set()
        self._in_flight: set[str] = set()
        self._last_config_mtime: Optional[float] = None

        self.reload_ssh_config()

    def _spawn(self, coro) -> None:
        """Track background tasks so shutdown can await them."""
        task = asyncio.ensure_future(coro)
        self._side_tasks.add(task)
        task.add_done_callback(self._side_tasks.discard)

    # ------------------------------------------------------------------
    # Computed views (parity with Swift store)
    # ------------------------------------------------------------------

    @property
    def ordered_host_states(self) -> list[HostMonitorState]:
        return [self.host_states[h.alias] for h in self.all_hosts if h.alias in self.host_states]

    @property
    def monitored_host_states(self) -> list[HostMonitorState]:
        return [s for s in self.ordered_host_states if s.is_monitored]

    @property
    def filtered_out_host_states(self) -> list[HostMonitorState]:
        return [s for s in self.ordered_host_states if not s.is_monitored]

    @property
    def online_host_count(self) -> int:
        return sum(1 for s in self.monitored_host_states if s.status.is_online)

    @property
    def online_slurm_hosts(self) -> list[HostMonitorState]:
        return [s for s in self.monitored_host_states if s.status.is_online and s.is_slurm_cluster]

    @property
    def all_online_gpus(self) -> list[tuple[HostMonitorState, "GPUMetric"]]:
        result = []
        for host in self.monitored_host_states:
            if host.status.is_online:
                for gpu in host.gpus:
                    result.append((host, gpu))
        return result

    @property
    def idle_gpus(self) -> list[tuple[HostMonitorState, "GPUMetric"]]:
        threshold = self.settings.idle_threshold
        return [(h, g) for h, g in self.all_online_gpus if g.is_idle(threshold)]

    @property
    def slurm_free_nodes(self) -> list[tuple[HostMonitorState, SlurmNodeMetric]]:
        result = []
        for host in self.online_slurm_hosts:
            if host.slurm:
                for node in host.slurm.free_gpu_nodes:
                    result.append((host, node))
        return result

    @property
    def slurm_total_gpu_count(self) -> int:
        return sum(h.slurm.total_gpus if h.slurm else 0 for h in self.online_slurm_hosts)

    @property
    def slurm_free_gpu_count(self) -> int:
        return sum(h.slurm.free_gpus if h.slurm else 0 for h in self.online_slurm_hosts)

    @property
    def slurm_allocated_gpu_count(self) -> int:
        return sum(h.slurm.allocated_gpus if h.slurm else 0 for h in self.online_slurm_hosts)

    @property
    def all_slurm_jobs(self) -> list[tuple[HostMonitorState, "SlurmJobMetric"]]:
        result = []
        for host in self.online_slurm_hosts:
            if host.slurm:
                for job in host.slurm.jobs:
                    result.append((host, job))
        return result

    @property
    def my_slurm_job_count(self) -> int:
        return sum(len(h.slurm.my_jobs) if h.slurm else 0 for h in self.online_slurm_hosts)

    @property
    def all_processes(self) -> list[tuple[HostMonitorState, "GPUMetric", "GPUProcess"]]:
        result = []
        for host, gpu in self.all_online_gpus:
            for proc in gpu.processes:
                result.append((host, gpu, proc))
        return result

    @property
    def total_gpu_count(self) -> int:
        return len(self.all_online_gpus) + self.slurm_total_gpu_count

    @property
    def total_free_gpu_count(self) -> int:
        return len(self.idle_gpus) + self.slurm_free_gpu_count

    @property
    def average_cluster_gpu_utilization(self) -> float:
        utils = [g.gpu_utilization for _, g in self.all_online_gpus if g.gpu_utilization is not None]
        if not utils:
            return 0
        return sum(utils) / len(utils)

    @property
    def total_cluster_memory_used_mib(self) -> float:
        return sum(g.memory_used_mib for _, g in self.all_online_gpus if g.memory_used_mib is not None)

    @property
    def total_cluster_memory_total_mib(self) -> float:
        return sum(g.memory_total_mib for _, g in self.all_online_gpus if g.memory_total_mib is not None)

    @property
    def cluster_memory_percent(self) -> float:
        total = self.total_cluster_memory_total_mib
        if total <= 0:
            return 0
        return (self.total_cluster_memory_used_mib / total) * 100

    @property
    def average_latency_ms(self) -> Optional[int]:
        latencies = [s.latency_ms for s in self.monitored_host_states if s.latency_ms is not None]
        if not latencies:
            return None
        return sum(latencies) // len(latencies)

    @property
    def group_summaries(self) -> list[GroupSummary]:
        buckets: dict[str, list[HostMonitorState]] = {}
        for host in self.monitored_host_states:
            buckets.setdefault(host.effective_group, []).append(host)
        summaries = []
        for name in sorted(buckets.keys()):
            hosts = buckets[name]
            online = [h for h in hosts if h.status.is_online]
            total_gpus = sum(h.total_managed_gpu_count for h in online)
            free_gpus = 0
            threshold = self.settings.idle_threshold
            for host in online:
                free_gpus += len(host.idle_gpus(threshold))
                free_gpus += host.slurm.free_gpus if host.slurm else 0
            summaries.append(GroupSummary(
                name=name,
                total_hosts=len(hosts),
                online_hosts=len(online),
                total_gpus=total_gpus,
                idle_gpus=free_gpus,
            ))
        return summaries

    # ------------------------------------------------------------------
    # Free GPU watch & Slurm job notices. Both only look at samples the
    # poller takes anyway; they never connect to a host by themselves.
    # ------------------------------------------------------------------

    @property
    def gpu_watch(self) -> Optional[GPUWatch]:
        return self._gpu_watcher.watch if self._gpu_watcher else None

    def start_gpu_watch(self, watch: GPUWatch) -> None:
        self._gpu_watcher = FreeGPUWatcher(watch)
        self._notify()

    def cancel_gpu_watch(self) -> None:
        self._gpu_watcher = None
        self._notify()

    def _sample_succeeded(self, state: HostMonitorState) -> None:
        alias = state.config.alias
        if self._gpu_watcher is not None:
            hit = self._gpu_watcher.observe(alias, state, self.settings.idle_threshold)
            if hit is not None:
                self._gpu_watcher = None    # fires once
                if self.on_gpu_watch_hit is not None:
                    self.on_gpu_watch_hit(hit)
        # Tracked even while switched off, so switching on needs no new baseline.
        changes = self._job_tracker.observe(alias, state.slurm)
        if changes and self.settings.slurm_job_notifications and self.on_job_changes is not None:
            self.on_job_changes(alias, changes)

    def _sample_failed(self, alias: str) -> None:
        if self._gpu_watcher is not None:
            self._gpu_watcher.sample_failed(alias)
        self._job_tracker.forget(alias)

    # ------------------------------------------------------------------
    # Configuration & rules
    # ------------------------------------------------------------------

    def reload_ssh_config(self) -> None:
        path = self.settings.ssh_config_path
        expanded = expand_tilde(path)
        try:
            self._last_config_mtime = os.path.getmtime(expanded)
        except OSError:
            pass

        try:
            parsed = self.ssh_config_parser.parse_file(path)
            self.all_hosts = parsed
            self.config_error = None
            self._reconcile_host_states()
        except Exception as exc:  # noqa: BLE001 — mirror Swift's catch
            self.all_hosts = []
            self.host_states = {}
            self.config_error = str(exc)
        self.last_config_reload = time.time()
        self._notify()

    def update_settings(self, mutate) -> None:
        previous_path = self.settings.ssh_config_path
        mutate(self.settings)
        self.settings_store.save(self.settings)

        if self.settings.ssh_config_path != previous_path:
            self.reload_ssh_config()
        else:
            self._reconcile_host_states()
        self._notify()

        # Immediately poll newly enabled hosts
        self._spawn(self._poll_newly_monitored_hosts())

    def toggle_host_selection(self, alias: str) -> None:
        currently_monitored = self.host_states.get(alias).is_monitored if alias in self.host_states else False
        self.set_host_selected(alias, not currently_monitored)

    def set_host_selected(self, alias: str, selected: bool) -> None:
        settings_copy = AppSettings.from_dict(self.settings.to_dict())
        settings_copy.manual_overrides.pop(alias, None)
        host = next((h for h in self.all_hosts if h.alias == alias), None)
        auto_monitored = (
            self.rule_engine.evaluate(host, settings_copy).is_monitored if host else False
        )

        override = (
            ManualHostOverride.auto if selected == auto_monitored
            else (ManualHostOverride.force_enable if selected else ManualHostOverride.force_disable)
        )
        self.set_manual_override(alias, override)
        if not selected and override is not ManualHostOverride.force_disable:
            self.ssh_client.close_control_master(alias, self.settings.ssh_config_path)

    def set_hosts_selected(self, aliases: list[str], selected: bool) -> None:
        def mutate(s: AppSettings) -> None:
            for alias in aliases:
                probe = AppSettings.from_dict(s.to_dict())
                probe.manual_overrides.pop(alias, None)
                host = next((h for h in self.all_hosts if h.alias == alias), None)
                auto_monitored = (
                    self.rule_engine.evaluate(host, probe).is_monitored if host else False
                )
                if selected == auto_monitored:
                    s.manual_overrides.pop(alias, None)
                else:
                    s.manual_overrides[alias] = (
                        ManualHostOverride.force_enable if selected else ManualHostOverride.force_disable
                    )

        self.update_settings(mutate)
        if not selected:
            for alias in aliases:
                self.ssh_client.close_control_master(alias, self.settings.ssh_config_path)

    def set_manual_override(self, alias: str, override: ManualHostOverride) -> None:
        def mutate(s: AppSettings) -> None:
            if override is ManualHostOverride.auto:
                s.manual_overrides.pop(alias, None)
            else:
                s.manual_overrides[alias] = override

        self.update_settings(mutate)
        if override is ManualHostOverride.force_disable:
            self.ssh_client.close_control_master(alias, self.settings.ssh_config_path)

    def set_custom_group(self, alias: str, group: str) -> None:
        trimmed = group.strip()

        def mutate(s: AppSettings) -> None:
            if not trimmed:
                s.custom_groups.pop(alias, None)
            else:
                s.custom_groups[alias] = trimmed

        self.update_settings(mutate)

    def _reconcile_host_states(self) -> None:
        valid_aliases = {h.alias for h in self.all_hosts}
        self.host_states = {k: v for k, v in self.host_states.items() if k in valid_aliases}

        for host in self.all_hosts:
            evaluation = self.rule_engine.evaluate(host, self.settings)
            existing = self.host_states.get(host.alias)
            if existing is not None:
                became_monitored = not existing.is_monitored and evaluation.is_monitored
                existing.config = host
                existing.is_monitored = evaluation.is_monitored
                existing.effective_group = evaluation.group
                existing.match_reason = evaluation.reason
                existing.matched_rule_id = evaluation.matched_rule_id
                if not evaluation.is_monitored:
                    existing.status = HostConnectionStatus.idle()
                    self._sample_failed(host.alias)
                elif became_monitored:
                    existing.status = HostConnectionStatus.connecting()
                    existing.last_updated = None
            else:
                self.host_states[host.alias] = HostMonitorState(
                    config=host,
                    status=HostConnectionStatus.connecting() if evaluation.is_monitored else HostConnectionStatus.idle(),
                    is_monitored=evaluation.is_monitored,
                    effective_group=evaluation.group,
                    match_reason=evaluation.reason,
                    matched_rule_id=evaluation.matched_rule_id,
                )

    # ------------------------------------------------------------------
    # Polling scheduler
    # ------------------------------------------------------------------

    def toggle_pause(self) -> None:
        self.is_paused = not self.is_paused
        self._notify()
        if not self.is_paused:
            self._spawn(self.refresh_all_now())

    def start_polling_loop(self) -> None:
        if self._poll_task is not None and not self._poll_task.done():
            return

        async def _loop() -> None:
            await self.refresh_all_now()
            while True:
                interval = max(1.0, self.settings.refresh_interval_seconds)
                await asyncio.sleep(interval)
                if not self.is_paused:
                    await self.refresh_all_now()

        self._poll_task = asyncio.ensure_future(_loop())

    async def shutdown(self) -> None:
        """Fully awaitable teardown: stop scheduler, cancel in-flight probes,
        then close every ControlMaster socket before the event loop goes away."""
        if self._poll_task is not None:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
            self._poll_task = None
        for task in list(self._side_tasks):
            task.cancel()
        if self._side_tasks:
            await asyncio.gather(*self._side_tasks, return_exceptions=True)
        # Give cancelled probes a beat to kill their ssh subprocesses
        for _ in range(20):
            if not self._in_flight:
                break
            await asyncio.sleep(0.05)
        await self.ssh_client.aclose_all_control_masters()

    async def refresh_all_now(self) -> None:
        if self.is_refreshing_all:
            return
        self.is_refreshing_all = True
        try:
            self._check_config_file_modified()
            targets = [s.config.alias for s in self.monitored_host_states]
            await self._poll_hosts_concurrently(targets)
        finally:
            self.is_refreshing_all = False
        self._notify()

    async def refresh_host(self, alias: str) -> None:
        await self._poll_single_host(alias)
        self._notify()

    async def probe_slurm_node_live_gpu(
        self,
        login_alias: str,
        node_name: str,
        job_id: Optional[str],
    ) -> SlurmLiveNodeSnapshot:
        return await self.ssh_client.probe_slurm_node_live_gpu(
            login_alias=login_alias,
            node_name=node_name,
            job_id=job_id,
            ssh_config_path=self.settings.ssh_config_path,
            timeout_seconds=max(8.0, self.settings.ssh_timeout_seconds),
        )

    async def _poll_newly_monitored_hosts(self) -> None:
        targets = [
            s.config.alias
            for s in self.monitored_host_states
            if s.last_updated is None or s.status.tag == "connecting"
        ]
        if targets:
            await self._poll_hosts_concurrently(targets)
            self._notify()

    def _check_config_file_modified(self) -> None:
        expanded = expand_tilde(self.settings.ssh_config_path)
        try:
            mtime = os.path.getmtime(expanded)
        except OSError:
            return
        if self._last_config_mtime != mtime:
            self.reload_ssh_config()

    async def _poll_hosts_concurrently(self, aliases: list[str]) -> None:
        if not aliases:
            return
        semaphore_count = min(self.MAX_CONCURRENCY, len(aliases))
        sem = asyncio.Semaphore(semaphore_count)

        async def _worker(alias: str) -> None:
            async with sem:
                await self._poll_single_host(alias)

        await asyncio.gather(*(_worker(a) for a in aliases))

    async def _poll_single_host(self, alias: str) -> None:
        if alias in self._in_flight:
            return
        state = self.host_states.get(alias)
        if state is None or not state.is_monitored:
            return

        self._in_flight.add(alias)
        try:
            if state.last_updated is None and state.status.tag == "idle":
                state.status = HostConnectionStatus.connecting()
                self._notify()

            snapshot = None
            failure: Optional[Exception] = None
            try:
                snapshot = await self.ssh_client.poll_host(
                    alias=alias,
                    ssh_config_path=self.settings.ssh_config_path,
                    timeout_seconds=self.settings.ssh_timeout_seconds,
                )
            except Exception as exc:  # noqa: BLE001
                failure = exc

            state = self.host_states.get(alias)
            if state is None or not state.is_monitored:
                # Unselected while the probe was in flight. The probe may have
                # opened its connection after we closed the previous one.
                await self.ssh_client.aclose_control_master(alias, self.settings.ssh_config_path)
                return

            if snapshot is None:
                self._sample_failed(alias)
                state.consecutive_failures += 1
                state.last_updated = time.time()
                if isinstance(failure, NvidiaSMIParseError) and failure.kind == NvidiaSMIParseError.NO_NVIDIA_SMI:
                    state.status = HostConnectionStatus.no_gpu()
                    state.gpus = []
                    state.slurm = None
                else:
                    state.status = HostConnectionStatus.error(str(failure))
            else:
                state.status = HostConnectionStatus.online()
                state.remote_hostname = snapshot.remote_hostname
                state.remote_username = snapshot.remote_username
                state.gpus = snapshot.gpus
                state.slurm = snapshot.slurm
                state.latency_ms = snapshot.latency_ms
                state.last_updated = snapshot.timestamp or time.time()
                state.consecutive_failures = 0

                max_history = max(20, self.settings.history_length)
                for gpu in snapshot.gpus:
                    sample = GPUSamplePoint(
                        timestamp=state.last_updated,
                        gpu_utilization=gpu.gpu_utilization if gpu.gpu_utilization is not None else 0,
                        memory_percent=gpu.memory_percent,
                        temperature_c=gpu.temperature_c if gpu.temperature_c is not None else 0,
                        power_draw_w=gpu.power_draw_w if gpu.power_draw_w is not None else 0,
                        fan_speed_percent=gpu.fan_speed_percent,
                    )
                    series = state.history_by_gpu.setdefault(gpu.id, [])
                    series.append(sample)
                    del series[:-max_history]

                if snapshot.slurm is not None and snapshot.slurm.total_gpus > 0:
                    host_load = snapshot.slurm.allocation_percent
                    total_mem = sum(n.memory_total_mib for n in snapshot.slurm.gpu_nodes)
                    alloc_mem = sum(n.memory_allocated_mib for n in snapshot.slurm.gpu_nodes)
                    host_mem = (alloc_mem / total_mem) * 100.0 if total_mem > 0 else 0
                else:
                    host_load = state.average_gpu_utilization
                    host_mem = state.memory_percent

                host_sample = GPUSamplePoint(
                    timestamp=state.last_updated,
                    gpu_utilization=host_load,
                    memory_percent=host_mem,
                    temperature_c=state.max_temperature_c if state.max_temperature_c is not None else 0,
                    power_draw_w=state.total_power_draw_w,
                    fan_speed_percent=None,
                )
                state.host_history.append(host_sample)
                del state.host_history[:-max_history]
                self._sample_succeeded(state)
        finally:
            self._in_flight.discard(alias)

    def _notify(self) -> None:
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:  # pragma: no cover
                pass
