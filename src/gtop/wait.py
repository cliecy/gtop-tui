"""`gtop-tui wait`: block until enough GPUs on one host are free.

stdout carries only the result (shell assignments); progress goes to stderr.
"""
from __future__ import annotations

import argparse
import asyncio
import shlex
import shutil
import signal
import sys
import tempfile
import time
from typing import Callable, Optional

from .models import IdleThreshold
from .settings_store import SettingsStore
from .ssh_client import SSHClient
from .watch import FreeGPUWatcher, GPUWatch, WatchHit

EXIT_OK = 0
EXIT_ERROR = 1          # no host could be sampled
EXIT_TIMEOUT = 124      # like timeout(1); argparse itself uses 2
EXIT_INTERRUPTED = 130
EXIT_TERMINATED = 143

INTERVAL_SECONDS = 10.0         # waits last for hours: go easy on shared servers
CONFIRM_SECONDS = 3.0           # after a first sample with enough free GPUs
MAX_FIRST_FAILURES = 3


class NoUsableHost(Exception):
    pass


def positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("必须是大于 0 的整数")
    return value


def duration(text: str) -> float:
    """`90`, `90s`, `30m`, `8h` -> seconds"""
    unit = {"s": 1, "m": 60, "h": 3600}.get(text[-1:].lower())
    try:
        value = float(text[:-1] if unit else text) * (unit or 1)
    except ValueError:
        value = 0
    if not 0 < value < float("inf"):
        raise argparse.ArgumentTypeError("应为秒数，或 90s / 30m / 8h 这样的时长")
    return value


def format_hit(hit: WatchHit) -> str:
    """Shell assignments, one per line, safe to `eval`."""
    values: dict[str, str] = {}
    if hit.cuda_visible_devices is not None:
        values["CUDA_VISIBLE_DEVICES"] = hit.cuda_visible_devices
    values["GTOP_HOST"] = hit.found.alias
    if hit.found.node is not None:
        values["GTOP_NODE"] = hit.found.node.name
        values["GTOP_SRUN"] = hit.srun_command or ""
    return "\n".join(f"{key}={shlex.quote(value)}" for key, value in values.items())


async def wait_for_gpus(
    client: SSHClient,
    watch: GPUWatch,
    config_path: str,
    ssh_timeout: float,
    threshold: IdleThreshold,
    log: Callable[[str], None],
) -> WatchHit:
    """Polls exactly `watch.hosts`, each at its own pace. Raises NoUsableHost
    when none of them ever answered."""
    watcher = FreeGPUWatcher(watch)
    ever_ok = False
    failures = dict.fromkeys(watch.hosts, 0)
    last_line: dict[str, str] = {}

    def progress(alias: str, line: str) -> None:
        if last_line.get(alias) != line:
            last_line[alias] = line
            log(f"{alias}: {line}")

    async def follow(alias: str) -> WatchHit:
        nonlocal ever_ok
        while True:
            try:
                snapshot = await client.poll_host(alias, config_path, ssh_timeout)
            except Exception as exc:  # noqa: BLE001 — any failed sample is just that
                watcher.sample_failed(alias)
                failures[alias] += 1
                progress(alias, f"采集失败：{exc}")
                if not ever_ok and all(n >= MAX_FIRST_FAILURES for n in failures.values()):
                    raise NoUsableHost from None
            else:
                ever_ok = True
                hit = watcher.observe(alias, snapshot, threshold)
                if hit is not None:
                    return hit
                candidates = watcher.candidates(alias, snapshot, threshold)
                if candidates is None:
                    progress(alias, "Slurm 未返回作业队列，本次采样不算")
                elif watcher.is_confirming(alias):
                    progress(alias, "已满足，再采样一次确认")
                else:
                    free = max((c.free for c in candidates), default=0)
                    total = max((c.total for c in candidates), default=0)
                    kind = "单节点最多空闲" if snapshot.slurm and snapshot.slurm.total_gpus else "空闲"
                    note = "" if total >= watch.count else f"（符合条件的 GPU 共 {total} 张，不足 {watch.count}）"
                    progress(alias, f"{kind} {free}，需要 {watch.count}{note}")
            await asyncio.sleep(CONFIRM_SECONDS if watcher.is_confirming(alias) else INTERVAL_SECONDS)

    tasks = [asyncio.ensure_future(follow(alias)) for alias in watch.hosts]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        return next(iter(done)).result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def run_wait(args: argparse.Namespace) -> int:
    settings = SettingsStore().load()
    watch = GPUWatch(count=args.gpus, hosts=tuple(dict.fromkeys(args.hosts)), model=args.model.strip())

    def log(message: str) -> None:
        print(f"[{time.strftime('%H:%M:%S')}] {message}", file=sys.stderr, flush=True)

    async def _run() -> int:
        # Own control directory: quitting must not cut a running TUI's connections.
        control_dir = tempfile.mkdtemp(prefix="gtop-", dir="/tmp")
        client = SSHClient(control_dir=control_dir)
        terminated = False
        main_task = asyncio.current_task()

        def on_sigterm() -> None:
            nonlocal terminated
            terminated = True
            main_task.cancel()

        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, on_sigterm)
        try:
            hit = await asyncio.wait_for(
                wait_for_gpus(
                    client, watch, args.config, settings.ssh_timeout_seconds, settings.idle_threshold, log,
                ),
                timeout=args.timeout,
            )
        except TimeoutError:
            log("等待超时，没有等到足够的空闲 GPU")
            return EXIT_TIMEOUT
        except NoUsableHost:
            log("所有主机都无法采集，已放弃")
            return EXIT_ERROR
        except asyncio.CancelledError:
            if terminated:
                return EXIT_TERMINATED
            raise
        finally:
            await client.aclose_all_control_masters()
            shutil.rmtree(control_dir, ignore_errors=True)
        log(f"{hit.place}: 空闲 {hit.found.free} 张，满足条件")
        print(format_hit(hit), flush=True)
        return EXIT_OK

    try:
        return asyncio.run(_run())
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
