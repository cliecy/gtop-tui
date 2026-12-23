"""Async SSH client — port of GTopCore/SSHClient.swift.

Reuses the system `ssh` binary with ControlMaster multiplexing so every
~/.ssh/config directive (ProxyJump, ProxyCommand, IdentityFile, ssh-agent,
Match) works unchanged.

Crucial detail kept from the Swift core: stdin/stdout/stderr use temporary
FILES, never OS pipes — the background ControlPersist mux daemon inherits
open FDs and would otherwise prevent pipe EOF (deadlocking waiters).
"""
from __future__ import annotations

import asyncio
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Optional

from .nvidia_smi import (
    NVIDIA_SMI_ONLY_PROBE_SCRIPT,
    REMOTE_PROBE_SCRIPT,
    NvidiaSMIParseError,
    NvidiaSMIParser,
)
from .ssh_config import expand_tilde
from .slurm import SlurmLiveNodeSnapshot, SlurmLiveProbeMethod


def _resolve_ssh_executable() -> str:
    """按 PATH 查找 ssh（NixOS 等没有 /usr/bin/ssh 的系统），找不到再回退 /usr/bin/ssh。"""
    return shutil.which("ssh", path=_build_subprocess_environment()["PATH"]) or "/usr/bin/ssh"


class SSHClientError(Exception):
    def __init__(self, kind: str, detail: str = ""):
        self.kind = kind
        self.detail = detail
        if kind == "timeout":
            super().__init__("SSH 连接或采集超时")
        elif kind == "authenticationFailed":
            super().__init__(f"SSH 认证失败（请确认已配置免密密钥或 ssh-agent）：{detail}")
        elif kind == "connectionFailed":
            super().__init__(f"SSH 连接失败：{detail}")
        else:
            super().__init__(f"无法启动本地 ssh 进程：{detail}")

    TIMEOUT = "timeout"
    AUTH_FAILED = "authenticationFailed"
    CONNECTION_FAILED = "connectionFailed"
    LAUNCH_FAILED = "launchFailed"


def default_control_dir() -> str:
    return f"/tmp/gtop-ssh-{os.getuid()}"


def _is_safe_slurm_token(token: str) -> bool:
    return bool(token) and all(ch.isalnum() or ch in "-_." for ch in token)


def _summarize_ssh_stderr(stderr: str, exit_code: int) -> str:
    lines = [
        ln.strip()
        for ln in stderr.splitlines()
        if ln.strip() and not ln.strip().startswith("Warning: Permanently added")
    ]
    if lines:
        return lines[-1]
    return f"退出码 {exit_code}"


class _ProcessOutput:
    __slots__ = ("exit_code", "stdout", "stderr")

    def __init__(self, exit_code: int, stdout: str, stderr: str):
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr


class SSHClient:
    # A file this old belongs to a session that is gone, not to a probe in flight.
    STALE_IO_SECONDS = 3600.0

    def __init__(self, control_dir: Optional[str] = None) -> None:
        self.control_dir = control_dir or default_control_dir()
        self.io_dir = f"{self.control_dir}/io"
        self.probe_script_path = f"{self.control_dir}/probe.sh"
        self.smi_only_script_path = f"{self.control_dir}/smi-only.sh"
        self._parser = NvidiaSMIParser()

        os.makedirs(self.control_dir, mode=0o700, exist_ok=True)
        os.makedirs(self.io_dir, mode=0o700, exist_ok=True)
        # Clean stale temp IO files from previous sessions. Another gtop-tui may
        # be running right now: its files must stay.
        oldest = time.time() - self.STALE_IO_SECONDS
        try:
            for item in os.listdir(self.io_dir):
                path = os.path.join(self.io_dir, item)
                try:
                    if os.path.getmtime(path) < oldest:
                        os.remove(path)
                except OSError:
                    pass
        except OSError:
            pass

        self._ensure_script(REMOTE_PROBE_SCRIPT, self.probe_script_path)
        self._ensure_script(NVIDIA_SMI_ONLY_PROBE_SCRIPT, self.smi_only_script_path)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def poll_host(self, alias: str, ssh_config_path: str, timeout_seconds: float) -> "HostPollSnapshot":  # noqa: F821
        self._ensure_script(REMOTE_PROBE_SCRIPT, self.probe_script_path)

        args = self._build_ssh_base_args(alias, ssh_config_path, timeout_seconds)
        args += ["/bin/sh", "-s"]

        start = time.monotonic()
        result = await self._run_subprocess(
            executable=_resolve_ssh_executable(),
            arguments=args,
            stdin_file=self.probe_script_path,
            timeout_seconds=timeout_seconds,
        )
        elapsed_ms = max(1, int((time.monotonic() - start) * 1000))

        stdout = result.stdout
        stderr = result.stderr.strip()

        if result.exit_code != 0 and not stdout.strip():
            cleaned = _summarize_ssh_stderr(stderr, result.exit_code)
            if "permission denied" in stderr.lower() or "host key verification failed" in stderr.lower():
                raise SSHClientError(SSHClientError.AUTH_FAILED, cleaned)
            raise SSHClientError(SSHClientError.CONNECTION_FAILED, cleaned)

        if "__GTOP_" in stdout and "__GTOP_END__" not in stdout and "__GTOP_ERR__" not in stdout:
            # Cut off half way: missing jobs or processes would read as "none".
            raise SSHClientError(SSHClientError.CONNECTION_FAILED, "采集中途断开，输出不完整")

        parsed = self._parser.parse(stdout)
        from .models import HostPollSnapshot  # local import to avoid cycles

        return HostPollSnapshot(
            remote_hostname=parsed.remote_hostname,
            remote_username=parsed.remote_username,
            gpus=parsed.gpus,
            slurm=parsed.slurm,
            latency_ms=elapsed_ms,
            timestamp=time.time(),
        )

    async def probe_slurm_node_live_gpu(
        self,
        login_alias: str,
        node_name: str,
        job_id: Optional[str],
        ssh_config_path: str,
        timeout_seconds: float,
    ) -> SlurmLiveNodeSnapshot:
        self._ensure_script(NVIDIA_SMI_ONLY_PROBE_SCRIPT, self.smi_only_script_path)
        if not _is_safe_slurm_token(node_name):
            raise SSHClientError(SSHClientError.CONNECTION_FAILED, f"非法的计算节点名称：{node_name}")
        if job_id is not None and not _is_safe_slurm_token(job_id):
            raise SSHClientError(SSHClientError.CONNECTION_FAILED, f"非法的作业 ID：{job_id}")

        base_args = self._build_ssh_base_args(login_alias, ssh_config_path, timeout_seconds)

        attempts: list[tuple[SlurmLiveProbeMethod, str]] = []
        if job_id:
            attempts.append((
                SlurmLiveProbeMethod.srun_overlap,
                f"srun --jobid={job_id} --overlap --nodes=1 --ntasks=1 -w {node_name} /bin/sh -s",
            ))
            attempts.append((
                SlurmLiveProbeMethod.direct_node_ssh,
                f"ssh -T -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new {node_name} /bin/sh -s",
            ))
        else:
            attempts.append((
                SlurmLiveProbeMethod.direct_node_ssh,
                f"ssh -T -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new {node_name} /bin/sh -s",
            ))

        last_error: Optional[Exception] = None
        collected_stderr: list[str] = []
        for method, remote_cmd in attempts:
            start = time.monotonic()
            try:
                result = await self._run_subprocess(
                    executable=_resolve_ssh_executable(),
                    arguments=base_args + [remote_cmd],
                    stdin_file=self.smi_only_script_path,
                    timeout_seconds=timeout_seconds,
                )
                elapsed_ms = max(1, int((time.monotonic() - start) * 1000))
                stdout = result.stdout
                stderr = result.stderr.strip()
                if stderr:
                    collected_stderr.append(stderr)

                if not stdout.strip():
                    msg = _summarize_ssh_stderr(stderr, result.exit_code)
                    last_error = SSHClientError(SSHClientError.CONNECTION_FAILED, msg)
                    continue

                parsed = self._parser.parse(stdout)
                return SlurmLiveNodeSnapshot(
                    node_name=node_name,
                    job_id=job_id,
                    method=method,
                    gpus=parsed.gpus,
                    latency_ms=elapsed_ms,
                    timestamp=time.time(),
                )
            except Exception as exc:  # noqa: BLE001 — mirror Swift's catch-all
                last_error = exc

        detail = str(last_error) if last_error else f"无法连接到计算节点 {node_name}"
        raw_stderr_all = "\n".join(collected_stderr).lower()
        # _summarize_ssh_stderr keeps only the LAST line, so an upstream
        # "Access denied by pam_slurm_adopt …" would be swallowed by a trailing
        # "Connection closed" line — check the FULL stderr for the real cause.
        access_denied = (
            "access denied" in raw_stderr_all
            or "permission denied" in raw_stderr_all
            or "pam_slurm_adopt" in raw_stderr_all
        )
        if job_id is None and access_denied:
            raise SSHClientError(
                SSHClientError.AUTH_FAILED,
                f"集群限制直接 SSH 登录计算节点 {node_name}（pam_slurm_adopt：需要你在该节点有活跃作业，当前：{detail}）。「实时探测」仅在节点上有你的运行中作业时可用——从作业列表 Enter 你的作业走 srun --jobid --overlap 探测。",
            )
        if last_error is not None:
            raise last_error
        raise SSHClientError(SSHClientError.CONNECTION_FAILED, detail)

    def close_control_master(self, alias: str, ssh_config_path: str) -> None:
        """Fire-and-forget variant safe to call from sync code."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self.aclose_control_master(alias, ssh_config_path))

    async def aclose_control_master(self, alias: str, ssh_config_path: str) -> None:
        expanded = expand_tilde(ssh_config_path)
        control_path = f"{self.control_dir}/%C"
        args: list[str] = []
        if os.path.isfile(expanded):
            args += ["-F", expanded]
        args += ["-o", f"ControlPath={control_path}", "-O", "exit", alias]
        try:
            proc = await asyncio.create_subprocess_exec(
                _resolve_ssh_executable(), *args,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=5)
        except (OSError, asyncio.TimeoutError):
            pass

    def close_all_control_masters(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self.aclose_all_control_masters())

    async def aclose_all_control_masters(self) -> None:
        try:
            entries = os.listdir(self.control_dir)
        except OSError:
            return
        sockets = [
            os.path.join(self.control_dir, entry)
            for entry in entries
            if entry not in ("io", "probe.sh", "smi-only.sh")
        ]

        async def _close(socket_path: str) -> None:
            try:
                proc = await asyncio.create_subprocess_exec(
                    _resolve_ssh_executable(), "-S", socket_path, "-O", "exit", "placeholder",
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(proc.wait(), timeout=5)
            except (OSError, asyncio.TimeoutError):
                pass

        if sockets:
            await asyncio.gather(*(_close(s) for s in sockets))

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _build_ssh_base_args(self, alias: str, ssh_config_path: str, timeout_seconds: float) -> list[str]:
        expanded = expand_tilde(ssh_config_path)
        connect_timeout = max(3, min(int(timeout_seconds) - 1, 6))
        control_path = f"{self.control_dir}/%C"

        args: list[str] = []
        if os.path.isfile(expanded):
            args += ["-F", expanded]
        args += [
            "-T",
            "-o", "BatchMode=yes",
            "-o", f"ConnectTimeout={connect_timeout}",
            "-o", "ServerAliveInterval=10",
            "-o", "ServerAliveCountMax=2",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", "ControlMaster=auto",
            "-o", "ControlPersist=90s",
            "-o", f"ControlPath={control_path}",
            "-o", "ClearAllForwardings=yes",
            alias,
        ]
        return args

    async def _run_subprocess(
        self,
        executable: str,
        arguments: list[str],
        stdin_file: Optional[str],
        timeout_seconds: float,
    ) -> _ProcessOutput:
        os.makedirs(self.io_dir, mode=0o700, exist_ok=True)
        token = uuid.uuid4().hex
        out_path = os.path.join(self.io_dir, f"out-{token}")
        err_path = os.path.join(self.io_dir, f"err-{token}")

        try:
            out_fh = open(out_path, "wb")
            err_fh = open(err_path, "wb")
        except OSError as exc:
            raise SSHClientError(SSHClientError.LAUNCH_FAILED, str(exc)) from exc

        in_fh = None
        if stdin_file:
            try:
                in_fh = open(stdin_file, "rb")
            except OSError:
                in_fh = None

        env = _build_subprocess_environment()

        async def _cleanup() -> None:
            for fh in (out_fh, err_fh, in_fh):
                try:
                    if fh:
                        fh.close()
                except OSError:
                    pass
            for path in (out_path, err_path):
                try:
                    os.remove(path)
                except OSError:
                    pass

        try:
            proc = await asyncio.create_subprocess_exec(
                executable,
                *arguments,
                stdin=in_fh if in_fh else asyncio.subprocess.DEVNULL,
                stdout=out_fh,
                stderr=err_fh,
                env=env,
            )
        except (OSError, ValueError) as exc:
            await _cleanup()
            raise SSHClientError(SSHClientError.LAUNCH_FAILED, str(exc)) from exc

        try:
            await asyncio.wait_for(proc.wait(), timeout=max(1.0, timeout_seconds))
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            # Reap after grace period
            for _ in range(10):
                if proc.returncode is not None:
                    break
                await asyncio.sleep(0.1)
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            await _cleanup()
            raise SSHClientError(SSHClientError.TIMEOUT) from None
        except asyncio.CancelledError:
            # Caller bailed (e.g. Esc out of a live drill-down while the probe
            # was in flight): kill the ssh child & clean temp files, keep the
            # shared ControlMaster socket alive, then re-raise.
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(asyncio.shield(proc.wait()), timeout=2)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
            await _cleanup()
            raise

        # Regular files never block on read even if a background ControlPersist
        # mux child inherited the FDs.
        try:
            with open(out_path, "rb") as fh:
                stdout = fh.read().decode("utf-8", errors="replace")
            with open(err_path, "rb") as fh:
                stderr = fh.read().decode("utf-8", errors="replace")
        finally:
            await _cleanup()

        return _ProcessOutput(proc.returncode or 0, stdout, stderr)

    @staticmethod
    def _ensure_script(script: str, path: str) -> None:
        data = script.encode("utf-8")
        try:
            with open(path, "rb") as fh:
                if fh.read() == data:
                    return
        except OSError:
            pass
        with open(path, "wb") as fh:
            fh.write(data)
        os.chmod(path, 0o600)


def _build_subprocess_environment() -> dict[str, str]:
    env = dict(os.environ)
    home = os.path.expanduser("~")
    extra_paths = [
        "/opt/homebrew/bin",
        "/opt/homebrew/sbin",
        "/usr/local/bin",
        f"{home}/.local/bin",
        f"/etc/profiles/per-user/{os.environ.get('USER', '')}/bin",
        "/run/current-system/sw/bin",
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]
    existing = [p for p in env.get("PATH", "").split(":") if p]
    merged: list[str] = []
    seen: set[str] = set()
    for entry in existing + extra_paths:
        if entry and entry not in seen:
            seen.add(entry)
            merged.append(entry)
    env["PATH"] = ":".join(merged)
    env["SSH_ASKPASS_REQUIRE"] = "never"
    return env
