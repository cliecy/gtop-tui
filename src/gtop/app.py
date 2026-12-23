"""GTop TUI — Textual frontend over the ported GTopCore logic.

Views: 主机选择 / 集群总览 / 空闲 GPU / 进程汇总 / Slurm.

CLI:
    gtop-tui                  interactive TUI
    gtop-tui wait <alias>...  block until enough GPUs on one host are free
    gtop-tui probe <alias>    one-shot probe of a single host (debug/CI)
    gtop-tui hosts            list hosts parsed from ~/.ssh/config
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import tempfile
import time

from rich.text import Text

from textual.app import App, ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.widgets import DataTable, Footer, Static

from . import __version__, desktop_notify, json_output
from .filters import FilterRuleEngine
from .models import (
    AppSettings,
    GPUMetric,
    HostMonitorState,
    SSHHostConfig,
)
from .render import (
    fmt_ago,
    fmt_mem_pair,
    fmt_pct,
    fmt_power,
    fmt_temp,
    make_bar,
    sparkline,
    temp_style,
    util_style,
)
from .settings_store import SettingsStore
from .ssh_client import SSHClient, SSHClientError
from .ssh_config import SSHConfigParser
from .slurm import SlurmJobMetric
from .store import ClusterMonitorStore
from .wait import duration, positive_int, run_wait
from .watch import JobChanges, WatchHit
from .watch_screen import WatchScreen


VIDEOS = {
    "picker": "view-picker",
    "overview": "view-overview",
    "idle": "view-idle",
    "processes": "view-processes",
    "slurm": "view-slurm",
    "detail": "view-detail",
    "node-live": "view-node-live",
}

VIEW_TITLES = {
    "picker": "主机选择器",
    "overview": "集群总览",
    "idle": "空闲 GPU 发现",
    "processes": "集群进程",
    "slurm": "Slurm 集群",
    "detail": "主机详情",
    "node-live": "Slurm 节点实时探测",
}


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _tx(content: str, style: str | None = None) -> Text:
    """Plain Text wrapper (never interprets rich markup — process cmdlines etc)."""
    return Text(content, style=style) if style else Text(content)


def _status_text(state: HostMonitorState) -> Text:
    st = state.status
    style_map = {
        "online": "green",
        "connecting": "cyan",
        "idle": "dim",
        "no_gpu": "yellow",
        "error": "red",
    }
    label = st.label
    if st.tag == "error" and st.error_detail:
        detail = st.error_detail
        if len(detail) > 40:
            detail = detail[:39] + "…"
        label = f"{label}({detail})"
    return _tx(label, style_map.get(st.tag))


def _job_list(jobs: list[SlurmJobMetric]) -> str:
    """`123 train、124 eval 等 5 个`: an ending array must not flood the screen."""
    names = "、".join(f"{j.job_id} {j.name}" if j.name != j.job_id else j.job_id for j in jobs[:3])
    return names if len(jobs) <= 3 else f"{names} 等 {len(jobs)} 个"


class GTopApp(App):
    CSS = """
    #status-bar {
        dock: top;
        height: 1;
        background: $panel;
        color: $text;
        padding: 0 1;
    }
    #view-title {
        height: 1;
        padding: 0 1;
        color: $accent;
        text-style: bold;
    }
    .view {
        height: 1fr;
    }
    .view.hidden {
        display: none;
    }
    #table-hosts, #table-gpus, #table-idle, #table-processes, #table-live-gpus {
        height: 1fr;
    }
    #table-host-summary {
        height: auto;
    }
    #table-detail-gpus {
        height: auto;
        max-height: 40%;
    }
    #table-detail-processes {
        height: 1fr;
    }
    #slurm-scroll {
        height: 1fr;
    }
    #slurm-scroll DataTable {
        height: auto;
    }
    .hint {
        height: auto;
        padding: 0 1;
        color: $text-muted;
    }
    """

    BINDINGS = [
        ("q", "quit", "退出"),
        ("1", "show_view('picker')", "主机"),
        ("2", "show_view('overview')", "总览"),
        ("3", "show_view('idle')", "空卡"),
        ("4", "show_view('processes')", "进程"),
        ("5", "show_view('slurm')", "Slurm"),
        ("w", "toggle_watch", "等空卡"),
        ("n", "toggle_job_notices", "作业通知"),
        ("r", "refresh_now", "刷新"),
        ("s", "reload_config", "重载配置"),
        ("space", "space_action", "勾选/暂停"),
        ("c", "copy_action", "复制"),
        ("a", "picker_all", "全选所见"),
        ("u", "picker_none", "全部取消"),
        ("+", "adjust_interval(1)", "加速"),
        ("-", "adjust_interval(-1)", "减速"),
    ]

    # textual key names: the above aliases bind the physical keys; the
    # canonical names "plus"/"minus" cover the numpad variants too.
    BINDINGS = BINDINGS + [
        ("plus", "adjust_interval(1)", "加速"),
        ("minus", "adjust_interval(-1)", "减速"),
        ("escape", "escape_view", "返回"),
    ]

    def __init__(self, store: ClusterMonitorStore | None = None):
        super().__init__()
        self._store: ClusterMonitorStore | None = store
        self.current_view = "overview"
        self._dirty = True
        self._cache: dict[str, dict[str, tuple]] = {}
        self._col_keys: dict[str, list] = {}
        # host detail view state
        self._detail_alias: str | None = None
        self._prev_view: str = "overview"
        # node-live drill-down state (generation counter guards stale writes)
        self._live_gen = 0
        self._live_task: "asyncio.Task | None" = None
        self._live_snapshot = None
        self._live_error: str | None = None
        self._live_header = ""

    # ------------------------------------------------------------------
    # Textual lifecycle
    # ------------------------------------------------------------------

    @property
    def store(self) -> ClusterMonitorStore:
        assert self._store is not None
        return self._store

    def compose(self) -> ComposeResult:
        yield Static("", id="status-bar")
        yield Static("", id="view-title")
        with Vertical(id="view-picker", classes="view"):
            yield DataTable(id="table-hosts", cursor_type="row", zebra_stripes=True)
        with Vertical(id="view-overview", classes="view"):
            yield DataTable(id="table-host-summary", cursor_type="row", zebra_stripes=True)
            yield DataTable(id="table-gpus", cursor_type="row", zebra_stripes=True)
        with Vertical(id="view-idle", classes="view"):
            yield Static("", id="idle-header", classes="hint")
            yield DataTable(id="table-idle", cursor_type="row", zebra_stripes=True)
        with Vertical(id="view-processes", classes="view"):
            yield DataTable(id="table-processes", cursor_type="row", zebra_stripes=True)
        with Vertical(id="view-slurm", classes="view"):
            with VerticalScroll(id="slurm-scroll"):
                yield Static("", id="slurm-header", classes="hint")
                yield DataTable(id="table-slurm-partitions", cursor_type="row", zebra_stripes=True)
                yield DataTable(id="table-slurm-nodes", cursor_type="row", zebra_stripes=True)
                yield DataTable(id="table-slurm-jobs", cursor_type="row", zebra_stripes=True)
        with Vertical(id="view-detail", classes="view"):
            yield Static("", id="detail-header", classes="hint")
            yield Static("", id="detail-gpu-title", classes="hint")
            yield DataTable(id="table-detail-gpus", cursor_type="row", zebra_stripes=True)
            yield Static("", id="detail-procs-title", classes="hint")
            yield DataTable(id="table-detail-processes", cursor_type="row", zebra_stripes=True)
        with Vertical(id="view-node-live", classes="view"):
            yield Static("", id="live-header", classes="hint")
            yield DataTable(id="table-live-gpus", cursor_type="row", zebra_stripes=True)
        yield Footer()

    # NOTE: visibility is managed via the `.hidden` class; see CSS `.view.hidden`.

    def on_mount(self) -> None:
        if self._store is None:
            self._store = ClusterMonitorStore(on_change=self._mark_dirty)
        self._store.on_change = self._mark_dirty
        self._store.on_gpu_watch_hit = self._on_gpu_watch_hit
        self._store.on_job_changes = self._on_job_changes

        for view_id in VIDEOS.values():
            container = self.query_one(f"#{view_id}")
            container.add_class("hidden")
        self._setup_tables()
        self.set_interval(0.4, self._tick)

        if not any(s.is_monitored for s in self.store.host_states.values()):
            self.action_show_view("picker")
        else:
            self.action_show_view("overview")
        self.store.start_polling_loop()
        # First paint: render synchronously instead of waiting for the 0.4s tick
        self._tick()

    async def on_unmount(self) -> None:
        # Awaitable teardown so ssh -O exit actually runs before the loop dies.
        self._cancel_live_task()
        if self._store is not None:
            try:
                await self._store.shutdown()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Table setup / generic reconcile
    # ------------------------------------------------------------------

    @staticmethod
    def _cell_token(cell) -> tuple:
        """Serialization of value AND style — plain-text-only caching would
        miss updates where e.g. a status label keeps its text but changes color."""
        if isinstance(cell, Text):
            return (cell.plain, str(cell.style))
        return (str(cell), "")

    def _reconcile_table(self, table_id: str, wanted: dict[str, list]) -> None:
        """Stable-key table reconcile:
        - key set/order unchanged  -> per-cell diff updates (keeps cursor & scroll)
        - key set/order changed    -> full rebuild in wanted order, cursor restored by key
        """
        table = self.query_one(f"#{table_id}", DataTable)
        cache = self._cache.setdefault(table_id, {})
        col_keys = self._col_keys.get(table_id, list(table.columns.keys()))
        wanted_keys = list(wanted.keys())
        current_order = [
            (rk.value if hasattr(rk, "value") else str(rk)) for rk in table.rows.keys()
        ]

        if current_order != wanted_keys:
            cursor_key = self._cursor_key(table_id)
            table.clear(columns=False)
            for key, cells in wanted.items():
                table.add_row(*cells, key=key)
            self._cache[table_id] = {
                key: tuple(self._cell_token(c) for c in cells)
                for key, cells in wanted.items()
            }
            if cursor_key in wanted:
                try:
                    table.move_cursor(row=table.get_row_index(cursor_key))
                except Exception:
                    pass
            elif table.row_count and cursor_key is None:
                try:
                    table.move_cursor(row=0, animate=False)
                except Exception:
                    pass
            return

        for key, cells in wanted.items():
            tokens = tuple(self._cell_token(c) for c in cells)
            if cache.get(key) == tokens:
                continue
            for col_key, cell in zip(col_keys, cells):
                try:
                    table.update_cell(key, col_key, cell, update_width=True)
                except Exception:
                    pass
            cache[key] = tokens

    def _show_only(self, view: str) -> None:
        visible_id = VIDEOS[view]
        for view_id in VIDEOS.values():
            container = self.query_one(f"#{view_id}")
            if view_id == visible_id:
                container.remove_class("hidden")
            else:
                container.add_class("hidden")
        self.query_one("#view-title", Static).update(
            f" {VIEW_TITLES.get(view, view)}"
        )

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def action_show_view(self, view: str) -> None:
        if view not in VIDEOS:
            return
        # Leaving the live drill-down must stop its probe loop
        if self.current_view == "node-live" and view != "node-live":
            self._cancel_live_task()
        self.current_view = view
        self._show_only(view)
        self._dirty = True
        focus_map = {
            "picker": "table-hosts",
            "overview": "table-gpus",
            "idle": "table-idle",
            "processes": "table-processes",
            "slurm": "table-slurm-nodes",
            "detail": "table-detail-gpus",
            "node-live": "table-live-gpus",
        }
        table = self.query_one(f"#{focus_map[view]}", DataTable)
        if not table.row_count:
            try:
                table.move_cursor(row=0, animate=False)
            except Exception:
                pass
        table.focus()
        self.refresh_bindings()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Keys that only do something in one view are only offered there."""
        if action in ("picker_all", "picker_none"):
            return self.current_view == "picker"
        if action == "toggle_job_notices":
            return self.current_view == "slurm"
        return True

    # ------------------------------------------------------------------
    # Free GPU watch & Slurm job notices
    # ------------------------------------------------------------------

    def action_toggle_watch(self) -> None:
        if self.store.gpu_watch is not None:
            self.store.cancel_gpu_watch()
            self.notify("已取消等待空卡", timeout=2)
            return
        aliases = [s.config.alias for s in self.store.monitored_host_states]
        if not aliases:
            self.notify("请先在主机选择器(1)勾选要监控的主机", timeout=3)
            return

        def start(watch) -> None:
            if watch is None:
                return
            self.store.start_gpu_watch(watch)
            if self.store.is_paused:
                self.notify("轮询已暂停，恢复后才会检测空卡", severity="warning", timeout=5)

        self.push_screen(WatchScreen(aliases), start)

    def action_toggle_job_notices(self) -> None:
        def mutate(s: AppSettings) -> None:
            s.slurm_job_notifications = not s.slurm_job_notifications
        self.store.update_settings(mutate)
        on = self.store.settings.slurm_job_notifications
        self.notify("我的作业开始或结束时会通知你" if on else "已关闭作业通知", timeout=3)

    def _on_gpu_watch_hit(self, hit: WatchHit) -> None:
        # Stays until dismissed (Esc / click): the user is probably away.
        self._alert(
            "有空闲 GPU 了",
            f"{hit.place} 空闲 {hit.found.free} 张",
            hit.srun_command or f"CUDA_VISIBLE_DEVICES={hit.cuda_visible_devices}",
            timeout=24 * 3600,
        )

    def _on_job_changes(self, alias: str, changes: JobChanges) -> None:
        for title, jobs in (("作业已开始", changes.started), ("作业已结束", changes.ended)):
            if jobs:
                self._alert(title, f"{alias}：{_job_list(jobs)}", timeout=60)

    def _alert(self, title: str, message: str, command: str = "", timeout: float = 60) -> None:
        """In-app notice + terminal bell + desktop notification."""
        if not self.is_running:
            return      # shutting down: the poller is stopped after the terminal is closed
        text = f"{message}\n{command}" if command else message
        # Host and job names are data, not markup.
        self.notify(text.replace("[", "\\["), title=title, timeout=timeout)
        self.bell()
        if not self.is_headless and self._driver is not None:
            desktop_notify.send(title, message, self._driver.write)

    def action_refresh_now(self) -> None:
        self.store._spawn(self.store.refresh_all_now())
        self.notify("已触发立即刷新", timeout=2)

    def action_reload_config(self) -> None:
        self.store.reload_ssh_config()
        self.notify("已重新解析 ~/.ssh/config", timeout=2)

    def action_space_action(self) -> None:  # binding target
        if self.current_view == "picker":
            self._toggle_picker_row()
        else:
            self.store.toggle_pause()
            self.notify("已暂停轮询" if self.store.is_paused else "恢复轮询", timeout=2)

    action_space = action_space_action

    def action_adjust_interval(self, delta: float) -> None:
        def mutate(s: AppSettings) -> None:
            s.refresh_interval_seconds = min(60.0, max(1.0, s.refresh_interval_seconds + delta))
        self.store.update_settings(mutate)
        self.notify(f"轮询间隔 {self.store.settings.refresh_interval_seconds:.0f}s", timeout=2)

    def action_picker_all(self) -> None:
        if self.current_view != "picker":
            return
        aliases = [
            s.config.alias for s in self.store.ordered_host_states
        ]
        self.store.set_hosts_selected(aliases, True)

    def action_picker_none(self) -> None:
        if self.current_view != "picker":
            return
        aliases = [s.config.alias for s in self.store.monitored_host_states]
        self.store.set_hosts_selected(aliases, False)

    def action_escape_view(self) -> None:
        self.clear_notifications()
        if self.current_view in ("detail", "node-live"):
            if self.current_view == "node-live":
                self._cancel_live_task()
            target = self._prev_view if self._prev_view in ("picker", "overview", "idle", "processes", "slurm") else "overview"
            self.action_show_view(target)

    # ------------------------------------------------------------------
    # Drill-down: host detail / Slurm node live probe
    # ------------------------------------------------------------------

    def on_data_table_row_selected(self, event) -> None:
        """Enter on a row: dispatch by table id (advisor-checked interaction)."""
        table_id = event.data_table.id if event.data_table else None
        if table_id not in ("table-hosts", "table-host-summary", "table-slurm-nodes", "table-slurm-jobs"):
            return
        row_key = event.row_key
        key = row_key.value if hasattr(row_key, "value") else str(row_key)
        if not key:
            return
        if table_id in ("table-hosts", "table-host-summary"):
            self._enter_host_detail(key)
        elif table_id == "table-slurm-nodes":
            alias, _sep, node = key.partition("::")
            if alias and node:
                job_id = self._my_job_on_node(alias, node)
                self._enter_node_live(alias, node, job_id)
        elif table_id == "table-slurm-jobs":
            alias, _sep, job_id = key.partition("::")
            if not (alias and job_id):
                return
            job = None
            for host, candidate in self.store.all_slurm_jobs:
                if host.config.alias == alias and candidate.job_id == job_id:
                    job = candidate
                    break
            if job is None:
                return
            if not job.expanded_nodes:
                self.notify(f"作业 {job_id} 尚未分配节点（{job.state.short_label(job.raw_state)}），无法下钻", timeout=4)
                return
            self._enter_node_live(alias, job.expanded_nodes[0], job_id)

    def _enter_host_detail(self, alias: str) -> None:
        self._prev_view = self.current_view
        self._detail_alias = alias
        self.action_show_view("detail")

    def _my_job_on_node(self, login_alias: str, node_name: str) -> str | None:
        """If the current user has a running job on this node, return its ID so
        the live probe can reuse it with `srun --jobid --overlap` (compressed
        node lists are pre-expanded by the parser)."""
        state = self.store.host_states.get(login_alias)
        slurm = state.slurm if state else None
        if slurm is None:
            return None
        for job in slurm.my_running_jobs:
            if node_name in job.expanded_nodes:
                return job.job_id
        return None

    def _enter_node_live(self, login_alias: str, node_name: str, job_id: str | None) -> None:
        self._prev_view = self.current_view
        self._cancel_live_task()
        self._live_gen += 1
        self._live_snapshot = None
        self._live_error = None
        self._live_header = self._live_header_text(login_alias, node_name, job_id)
        tag = f"{login_alias}::{node_name}"
        self._live_alias_node = tag
        self.action_show_view("node-live")
        self._spawn_live_task(login_alias, node_name, job_id, self._live_gen)

    def _live_header_text(self, alias: str, node: str, job_id: str | None) -> str:
        via = f"srun --jobid={job_id} --overlap（作业内）" if job_id else "登录节点 SSH 直连"
        return f" {alias} → {node} · {via} · Esc 返回并停止探测"

    def _spawn_live_task(self, alias: str, node: str, job_id: str | None, gen: int) -> None:
        async def _loop() -> None:
            interval = max(3.0, self.store.settings.refresh_interval_seconds)
            while (
                self._live_gen == gen
                and self.current_view == "node-live"
                and self.is_running
            ):
                try:
                    snapshot = await self.store.probe_slurm_node_live_gpu(alias, node, job_id)
                except asyncio.CancelledError:
                    raise
                except SSHClientError as exc:
                    if self._live_gen == gen:
                        # exc.detail drops the generic "请确认免密钥…" prefix —
                        # for pam_slurm_adopt denials that prefix is misleading
                        self._live_error = exc.detail or str(exc)
                        self._dirty = True
                except Exception as exc:
                    if self._live_gen == gen:
                        self._live_error = str(exc)
                        self._dirty = True
                else:
                    if self._live_gen == gen:
                        # generation check: stale loops must not overwrite a
                        # re-entered view's data
                        self._live_snapshot = snapshot
                        self._live_error = None
                        self._live_header = self._live_header_text(alias, node, job_id)
                        self._dirty = True
                await asyncio.sleep(interval)

        self._live_task = asyncio.ensure_future(_loop())

    def _cancel_live_task(self) -> None:
        if self._live_task is not None:
            self._live_gen += 1  # invalidate any in-flight write-back
            self._live_task.cancel()
            self._live_task = None

    def action_copy_action(self) -> None:  # binding target
        if self.current_view == "idle":
            self._copy_cuda_visible_devices(all_of_host=False)
        elif self.current_view == "slurm":
            self._copy_srun_command()
        elif self.current_view == "picker":
            self._copy_ssh_command()

    action_copy = action_copy_action

    def _mark_dirty(self) -> None:
        self._dirty = True

    def _tick(self) -> None:
        if not self.is_running:
            return      # shutting down: Textual removes the widgets before it stops the timer
        if len(self.screen_stack) > 1:
            return      # a dialog is open; older Textual would look for our widgets in it
        self._render_status_bar()
        if self._dirty:
            self._dirty = False
            try:
                self._render_current_view()
            except Exception as exc:  # pragma: no cover
                self.query_one("#status-bar", Static).update(
                    f" 渲染异常: {exc}"
                )

    # ------------------------------------------------------------------
    # Cursor helpers
    # ------------------------------------------------------------------

    def _cursor_key(self, table_id: str) -> str | None:
        table = self.query_one(f"#{table_id}", DataTable)
        try:
            row_key = table.current_row
            if row_key is None:
                return None
            return row_key.value if hasattr(row_key, "value") else str(row_key)
        except Exception:
            try:
                coord = table.cursor_coordinate
                row_key, _col = table.coordinate_to_cell_key(coord)
                return row_key.value if hasattr(row_key, "value") else str(row_key)
            except Exception:
                return None

    def _toggle_picker_row(self) -> None:
        key = self._cursor_key("table-hosts")
        if key:
            self.store.toggle_host_selection(key)

    def _copy_cuda_visible_devices(self, all_of_host: bool) -> None:
        key = self._cursor_key("table-idle")
        if not key:
            self.notify("请先选中一行空闲 GPU", timeout=2)
            return
        host_alias = key.split("::")[0]
        threshold = self.store.settings.idle_threshold
        state = self.store.host_states.get(host_alias)
        if state is None:
            return
        idle_indexes = [str(g.index) for g in state.idle_gpus(threshold)]
        if all_of_host:
            if not idle_indexes:
                self.notify("该主机当前没有空闲 GPU", timeout=2)
                return
            export = ",".join(idle_indexes)
        else:
            export = key.split("::")[1]
        text = f"CUDA_VISIBLE_DEVICES={export}"
        self.copy_to_clipboard(text)
        self.notify(f"已发送复制请求: {text}（{host_alias}）", timeout=4)

    def _copy_srun_command(self) -> None:
        key = self._cursor_key("table-slurm-nodes")
        if not key:
            self.notify("请先在节点表选中一行", timeout=2)
            return
        host_alias, node_name = key.split("::", 1)
        for host, node in self.store.slurm_free_nodes:
            if host.config.alias == host_alias and node.name == node_name:
                cmd = node.suggested_srun_command()
                self.copy_to_clipboard(cmd)
                self.notify(f"已发送复制请求: {cmd}", timeout=4)
                return
        self.notify("该节点当前没有可调度的空闲 GPU", timeout=3)

    def _copy_ssh_command(self) -> None:
        key = self._cursor_key("table-hosts")
        if not key:
            return
        self.copy_to_clipboard(f"ssh {key}")
        self.notify(f"已复制 ssh {key}", timeout=3)

    # ------------------------------------------------------------------
    # Rendering: status bar
    # ------------------------------------------------------------------

    def _render_status_bar(self) -> None:
        store = self.store
        line = Text()
        line.append(f" gtop-tui v{__version__} ", style="bold")
        watch = store.gpu_watch
        if watch is not None:
            line.append(f"│ 等待 {watch.count} 张空卡 ", style="bold yellow")
        line.append("│", style="dim")
        line.append(f" 在线 {store.online_host_count}/{len(store.monitored_host_states)} 主机 ", style="cyan")
        line.append("│", style="dim")
        line.append(f" GPU {store.total_gpu_count} 张 · 空闲 {store.total_free_gpu_count} ", style="green")
        line.append(f"利用率 {fmt_pct(store.average_cluster_gpu_utilization)} ", util_style(store.average_cluster_gpu_utilization))
        line.append(f"显存 {fmt_mem_pair(store.total_cluster_memory_used_mib, store.total_cluster_memory_total_mib)} ", style="magenta")
        if store.slurm_total_gpu_count:
            line.append(" │ ", style="dim")
            line.append(
                f"Slurm 空闲 {store.slurm_free_gpu_count}/{store.slurm_total_gpu_count}",
                "green" if store.slurm_free_gpu_count else "dim",
            )
            if store.my_slurm_job_count:
                line.append(f" · 我的作业 {store.my_slurm_job_count}", style="cyan")
        latency = store.average_latency_ms
        line.append(" │ ", style="dim")
        line.append(f"{store.settings.refresh_interval_seconds:.0f}s", style="dim")
        if latency is not None:
            line.append(f" · {latency}ms", style="dim")
        if store.is_paused:
            line.append(" · 已暂停 ⏸", style="yellow")
        if store.config_error:
            line.append(f" · 配置错误: {store.config_error}", style="red")
        self.query_one("#status-bar", Static).update(line)

    # ------------------------------------------------------------------
    # Rendering: view dispatch
    # ------------------------------------------------------------------

    def _render_current_view(self) -> None:
        if self.current_view == "picker":
            self._render_hosts()
        elif self.current_view == "overview":
            self._render_overview()
        elif self.current_view == "idle":
            self._render_idle()
        elif self.current_view == "processes":
            self._render_processes()
        elif self.current_view == "slurm":
            self._render_slurm()
        elif self.current_view == "detail":
            self._render_detail()
        elif self.current_view == "node-live":
            self._render_node_live()

    def _render_hosts(self) -> None:
        table_id = "table-hosts"
        table = self.query_one(f"#{table_id}", DataTable)
        rows: dict[str, list] = {}
        for state in self.store.ordered_host_states:
            cfg = state.config
            selected_marker = _tx("●", "green") if state.is_monitored else _tx("○", "dim")
            gpu_hint = _tx(
                f"{len(state.gpus)} GPU" if state.gpus else "",
                "dim",
            )
            rows[cfg.alias] = [
                selected_marker,
                _tx(cfg.alias, "bold" if state.is_monitored else None),
                _tx(state.effective_group),
                _status_text(state),
                _tx(str(cfg.connection_summary)),
                gpu_hint,
                _tx(state.match_reason, "dim"),
            ]
        self._reconcile_table(table_id, rows)

    def _render_overview(self) -> None:
        store = self.store
        # Host summary table
        host_id = "table-host-summary"
        table = self.query_one(f"#{host_id}", DataTable)
        host_rows: dict[str, list] = {}
        now = time.time()
        for state in store.monitored_host_states:
            load = state.effective_load_percent
            host_rows[state.config.alias] = [
                _tx(state.config.alias, "bold"),
                _tx(state.effective_group),
                _status_text(state),
                _tx(str(state.total_managed_gpu_count)),
                make_bar(load),
                _tx(fmt_mem_pair(state.total_memory_used_mib, state.total_memory_total_mib)),
                _tx(fmt_ago(state.last_updated, now), "dim" if state.status.is_online else "yellow"),
            ]
        self._reconcile_table(host_id, host_rows)

        # GPU matrix
        gpu_id = "table-gpus"
        table = self.query_one(f"#{gpu_id}", DataTable)
        gpu_rows: dict[str, list] = {}
        for host, gpu in store.all_online_gpus:
            key = f"{host.config.alias}::{gpu.index}"
            history = host.history_by_gpu.get(gpu.id, [])
            utils = [p.gpu_utilization for p in history]

            users = {p.user for p in gpu.processes}
            user_hint = ",".join(sorted(users)) if users else ""
            if len(user_hint) > 18:
                user_hint = user_hint[:17] + "…"

            gpu_rows[key] = [
                _tx(host.config.alias),
                _tx(str(gpu.index)),
                _tx(gpu.short_name),
                make_bar(gpu.gpu_utilization or 0),
                make_bar(gpu.memory_percent),
                _tx(fmt_mem_pair(gpu.memory_used_mib, gpu.memory_total_mib)),
                _tx(fmt_temp(gpu.temperature_c), temp_style(gpu.temperature_c)),
                _tx(fmt_power(gpu.power_draw_w, gpu.power_limit_w)),
                _tx(gpu.pstate or "—", "dim"),
                sparkline(utils),
                _tx(str(len(gpu.processes))),
                _tx(user_hint, "cyan" if users else "dim"),
            ]
        self._reconcile_table(gpu_id, gpu_rows)

    def _render_idle(self) -> None:
        store = self.store
        table_id = "table-idle"
        table = self.query_one(f"#{table_id}", DataTable)
        t = store.settings.idle_threshold
        header = self.query_one("#idle-header", Static)
        header.update(
            f" 阈值: 利用率≤{t.max_gpu_utilization:.0f}% · 显存≤{t.max_memory_percent:.0f}% "
            f"(或 ≤{t.max_memory_mib:.0f}MiB){' · 且无进程' if t.require_no_processes else ''}"
            f" —— 共 {len(store.idle_gpus)} 张空闲卡 · c 复制 CUDA_VISIBLE_DEVICES"
        )
        rows: dict[str, list] = {}
        for host, gpu in store.idle_gpus:
            key = f"{host.config.alias}::{gpu.index}"
            rows[key] = [
                _tx(host.config.alias, "bold"),
                _tx(str(gpu.index)),
                _tx(gpu.short_name),
                make_bar(gpu.gpu_utilization or 0, color="green"),
                make_bar(gpu.memory_percent, color="green"),
                _tx(fmt_temp(gpu.temperature_c), temp_style(gpu.temperature_c)),
                _tx(fmt_power(gpu.power_draw_w, gpu.power_limit_w)),
                _tx(gpu.driver_version or "—", "dim"),
            ]
        self._reconcile_table(table_id, rows)

    def _render_processes(self) -> None:
        store = self.store
        table_id = "table-processes"
        table = self.query_one(f"#{table_id}", DataTable)
        rows: dict[str, list] = {}
        entries = list(store.all_processes)
        entries.sort(
            key=lambda e: (e[2].used_memory_mib if e[2].used_memory_mib is not None else -1),
            reverse=True,
        )
        for host, gpu, proc in entries:
            key = f"{host.config.alias}::{gpu.index}::{proc.pid}::{proc.type.short_label}"
            rows[key] = [
                _tx(host.config.alias),
                _tx(str(gpu.index)),
                _tx(proc.type.short_label, "green" if proc.type.value == "Compute" else "magenta"),
                _tx(str(proc.pid)),
                _tx(proc.user, "cyan"),
                _tx(f"{proc.used_memory_mib:.0f}M" if proc.used_memory_mib is not None else "—"),
                _tx(proc.elapsed_time or "—", "dim"),
                _tx(proc.display_name),
            ]
        self._reconcile_table(table_id, rows)

    def _render_slurm(self) -> None:
        store = self.store
        hosts = store.online_slurm_hosts
        if not hosts:
            for tid in ("table-slurm-partitions", "table-slurm-nodes", "table-slurm-jobs"):
                self._reconcile_table(tid, {})
            self.query_one("#slurm-header", Static).update("")
            return

        # Partitions
        part_id = "table-slurm-partitions"
        table = self.query_one(f"#{part_id}", DataTable)
        part_rows: dict[str, list] = {}
        for host in hosts:
            if not host.slurm:
                continue
            for part in host.slurm.partitions:
                key = f"{host.config.alias}::{part.name}"
                part_rows[key] = [
                    _tx(part.name + ("*" if part.is_default else ""), "bold" if part.is_default else None),
                    _tx(part.availability, "green" if part.availability == "up" else "yellow"),
                    _tx(str(part.total_nodes)),
                    _tx(str(part.total_gpus)),
                    _tx(str(part.allocated_gpus)),
                    _tx(str(part.free_gpus), "green" if part.free_gpus else "dim"),
                    _tx(", ".join(part.gpu_types) or "—"),
                ]
        self._reconcile_table(part_id, part_rows)

        # Nodes
        node_id = "table-slurm-nodes"
        table = self.query_one(f"#{node_id}", DataTable)
        node_rows: dict[str, list] = {}
        for host in hosts:
            if not host.slurm:
                continue
            for node in host.slurm.gpu_nodes:
                key = f"{host.config.alias}::{node.name}"
                cat_style = {
                    "idle": "green",
                    "mixed": "yellow",
                    "allocated": "red",
                    "draining": "magenta",
                    "down": "red strikethrough",
                    "other": "dim",
                }.get(node.state_category.value, "dim")
                node_rows[key] = [
                    _tx(node.name),
                    _tx(",".join(node.partitions) or "—", "dim"),
                    _tx(node.state_category.display_name, cat_style),
                    _tx(node.gpu_type),
                    _tx(f"{node.allocated_gpus}/{node.total_gpus} 已用"),
                    _tx(str(node.free_gpus), "green" if node.free_gpus else "dim"),
                    make_bar(node.cpu_allocation_percent, color="cyan"),
                    _tx(f"{node.memory_allocated_mib / 1024:.0f}/{node.memory_total_mib / 1024:.0f}G"),
                    _tx(f"{node.cpu_load:.1f}" if node.cpu_load is not None else "—", "dim"),
                    _tx(node.reason or "", "red" if node.reason else None),
                ]
        self._reconcile_table(node_id, node_rows)

        # Jobs
        job_id = "table-slurm-jobs"
        table = self.query_one(f"#{job_id}", DataTable)
        job_rows: dict[str, list] = {}
        for host, job in store.all_slurm_jobs:
            key = f"{host.config.alias}::{job.job_id}"
            is_mine = job.is_owned_by(host.slurm.current_user)
            style = "bold cyan" if is_mine else None
            nodes = ",".join(job.expanded_nodes[:3]) + ("…" if len(job.expanded_nodes) > 3 else "")
            job_rows[key] = [
                _tx(job.job_id, style),
                _tx(job.user, style),
                _tx(job.name, style),
                _tx(job.partition, "dim"),
                _tx(job.state.short_label(job.raw_state), "green" if job.state.is_running else "yellow"),
                _tx(str(job.gpu_count) if job.gpu_count else "—"),
                _tx(f"{job.elapsed_time}", "dim"),
                _tx(nodes, "dim"),
                _tx(job.reason, "yellow" if job.reason else None),
            ]
        self._reconcile_table(job_id, job_rows)

        header = self.query_one("#slurm-header", Static)
        chunks = []
        for host in hosts:
            if host.slurm:
                chunks.append(
                    f" {host.config.alias} · 总 {host.slurm.total_gpus} 卡 · "
                    f"空闲 {host.slurm.free_gpus} · 作业 {len(host.slurm.jobs)} 条"
                    f"（我的 {len(host.slurm.my_jobs)}）· c 复制节点 srun 命令"
                )
        if store.settings.slurm_job_notifications:
            chunks.append("作业通知已开")
        header.update(" · ".join(chunks))

    # ------------------------------------------------------------------
    # Rendering: host detail & node-live drill-down
    # ------------------------------------------------------------------

    def _render_detail(self) -> None:
        alias = self._detail_alias
        state = self.store.host_states.get(alias) if alias else None
        if state is None:
            self.query_one("#detail-header", Static).update(f" 未知主机：{alias}")
            self._reconcile_table("table-detail-gpus", {})
            self._reconcile_table("table-detail-processes", {})
            return

        now = time.time()
        cfg = state.config
        age = fmt_ago(state.last_updated, now)
        header_bits = [f" {cfg.alias} · {state.effective_group} · {cfg.connection_summary}"]
        if state.last_updated:
            header_bits.append(f"状态 {state.status.label} · 采样 {age}")
        else:
            header_bits.append(f"状态 {state.status.label} · 从未采样")
        if state.slurm is not None:
            header_bits.append("Slurm 登录节点 · 按 5 查看集群看板")
        if not state.is_monitored:
            header_bits.append("未监控 · 在选择器(1)按空格勾选")
        if state.status.error_detail:
            header_bits.append(state.status.error_detail)
        self.query_one("#detail-header", Static).update(" · ".join(header_bits))

        gpu_rows: dict[str, list] = {}
        if state.status.is_online:
            for gpu in state.gpus:
                history = state.history_by_gpu.get(gpu.id, [])
                utils = [p.gpu_utilization for p in history]
                users = {p.user for p in gpu.processes}
                user_hint = ",".join(sorted(users))
                if len(user_hint) > 18:
                    user_hint = user_hint[:17] + "…"
                key = f"{alias}::{gpu.index}"
                gpu_rows[key] = [
                    _tx(str(gpu.index)),
                    _tx(gpu.short_name),
                    make_bar(gpu.gpu_utilization or 0),
                    make_bar(gpu.memory_percent),
                    _tx(fmt_mem_pair(gpu.memory_used_mib, gpu.memory_total_mib)),
                    _tx(fmt_temp(gpu.temperature_c), temp_style(gpu.temperature_c)),
                    _tx(fmt_power(gpu.power_draw_w, gpu.power_limit_w)),
                    _tx(gpu.pstate or "—", "dim"),
                    sparkline(utils),
                    _tx(str(len(gpu.processes))),
                    _tx(user_hint, "cyan" if users else "dim"),
                ]
        self._reconcile_table("table-detail-gpus", gpu_rows)
        self.query_one("#detail-gpu-title", Static).update(
            f" GPU 矩阵（{len(gpu_rows)} 张）" if gpu_rows else " GPU 矩阵（无数据）"
        )

        proc_rows: dict[str, list] = {}
        procs = [(gpu, p) for gpu in state.gpus if gpu.processes for p in gpu.processes]
        procs.sort(key=lambda e: (e[1].used_memory_mib if e[1].used_memory_mib is not None else -1), reverse=True)
        for gpu, proc in procs:
            key = f"{gpu.index}::{proc.pid}::{proc.type.short_label}"
            proc_rows[key] = [
                _tx(str(gpu.index)),
                _tx(proc.type.short_label, "green" if proc.type.value == "Compute" else "magenta"),
                _tx(str(proc.pid)),
                _tx(proc.user, "cyan"),
                _tx(f"{proc.used_memory_mib:.0f}M" if proc.used_memory_mib is not None else "—"),
                _tx(proc.elapsed_time or "—", "dim"),
                _tx(proc.display_name),
            ]
        self._reconcile_table("table-detail-processes", proc_rows)
        self.query_one("#detail-procs-title", Static).update(
            f" 该主机进程（{len(proc_rows)} 条）" if proc_rows else " 该主机进程（无）"
        )

    def _render_node_live(self) -> None:
        now = time.time()
        header_bits = [self._live_header]
        snapshot = self._live_snapshot
        if snapshot is not None:
            header_bits.append(f"方法 {snapshot.method.display_name} · 延迟 {snapshot.latency_ms}ms · 采样 {fmt_ago(snapshot.timestamp, now)}")
        if self._live_error:
            # No 80/200-char truncation: the .hint Static wraps, and the
            # pam_slurm_adopt actionable tail MUST stay readable (advised by
            # adv-11 render check). Cap only against pathological stderr.
            err = self._live_error if len(self._live_error) <= 500 else self._live_error[:499] + "…"
            header_bits.append(f"探测失败：{err}（保留上次数据）")
        self.query_one("#live-header", Static).update(" · ".join(header_bits))

        rows: dict[str, list] = {}
        if snapshot is not None:
            for gpu in snapshot.gpus:
                users = {p.user for p in gpu.processes}
                user_hint = ",".join(sorted(users))
                if len(user_hint) > 18:
                    user_hint = user_hint[:17] + "…"
                key = f"live::{gpu.index}"
                rows[key] = [
                    _tx(str(gpu.index)),
                    _tx(gpu.short_name),
                    make_bar(gpu.gpu_utilization or 0),
                    make_bar(gpu.memory_percent),
                    _tx(fmt_mem_pair(gpu.memory_used_mib, gpu.memory_total_mib)),
                    _tx(fmt_temp(gpu.temperature_c), temp_style(gpu.temperature_c)),
                    _tx(fmt_power(gpu.power_draw_w, gpu.power_limit_w)),
                    _tx(gpu.pstate or "—", "dim"),
                    _tx(str(len(gpu.processes))),
                    _tx(user_hint, "cyan" if users else "dim"),
                ]
        self._reconcile_table("table-live-gpus", rows)

    # ------------------------------------------------------------------
    # Table headers (idempotent; called lazily on first render per table)
    # ------------------------------------------------------------------

    _HEADERS = {
        "table-hosts": ["✓", "主机", "分组", "状态", "连接", "GPU", "说明"],
        "table-host-summary": ["主机", "分组", "状态", "卡数", "负载", "显存", "更新"],
        "table-gpus": ["主机", "GPU", "型号", "利用率", "显存", "显存用量", "温度", "功耗", "P", "最近", "进程", "用户"],
        "table-idle": ["主机", "GPU", "型号", "利用率", "显存", "温度", "功耗", "驱动"],
        "table-processes": ["主机", "GPU", "类型", "PID", "用户", "显存", "时长", "命令"],
        "table-slurm-partitions": ["分区", "可用", "节点", "GPU 总", "已用", "空闲", "GPU 型号"],
        "table-slurm-nodes": ["节点", "分区", "状态", "GPU 型号", "已用/总", "空闲", "CPU", "内存(GiB)", "负载", "DRAIN 原因"],
        "table-slurm-jobs": ["ID", "用户", "名称", "分区", "状态", "GPUs", "时长", "节点", "排队原因"],
        "table-detail-gpus": ["GPU", "型号", "利用率", "显存", "显存用量", "温度", "功耗", "P", "最近", "进程", "用户"],
        "table-detail-processes": ["GPU", "类型", "PID", "用户", "显存", "时长", "命令"],
        "table-live-gpus": ["GPU", "型号", "利用率", "显存", "显存用量", "温度", "功耗", "P", "进程", "用户"],
    }

    def _setup_tables(self) -> None:
        for table_id, headers in self._HEADERS.items():
            table = self.query_one(f"#{table_id}", DataTable)
            if not table.columns:
                table.add_columns(*headers)
            self._col_keys[table_id] = list(table.columns.keys())


# ---------------------------------------------------------------------------
# CLI entry points
# ---------------------------------------------------------------------------

def _print_host_list(config_path: str, as_json: bool = False) -> int:
    parser = SSHConfigParser()
    try:
        hosts = parser.parse_file(config_path)
    except Exception as exc:
        print(f"解析失败: {exc}", file=sys.stderr)
        return 1
    engine = FilterRuleEngine()
    settings = SettingsStore().load()
    if as_json:
        entries = [(host, engine.evaluate(host, settings)) for host in hosts]
        print(json_output.dumps(json_output.hosts_document(entries)))
        return 0
    print(f"{'别名':<24} {'分组':<14} {'连接':<28} {'来源':<14} 说明")
    for host in hosts:
        evaluation = engine.evaluate(host, settings)
        mark = "●" if evaluation.is_monitored else " "
        print(
            f"{mark} {host.alias:<22} {evaluation.group:<14} "
            f"{host.connection_summary:<28} {host.source_file_name:<14} {evaluation.reason}"
        )
    print(f"\n共 {len(hosts)} 台主机；默认全部不连接，在 TUI 主机选择器中按空格勾选。")
    return 0


def _print_probe(alias: str, config_path: str, timeout: float, as_json: bool = False) -> int:
    async def _run(control_dir: str) -> int:
        client = SSHClient(control_dir=control_dir)
        try:
            snapshot = await client.poll_host(alias, config_path, timeout)
        except Exception as exc:
            print(f"探测 {alias} 失败: {exc}", file=sys.stderr)
            await client.aclose_all_control_masters()
            return 1
        await client.aclose_all_control_masters()
        if as_json:
            threshold = SettingsStore().load().idle_threshold
            print(json_output.dumps(json_output.probe_document(alias, snapshot, threshold)))
            return 0
        print(f"主机: {snapshot.remote_hostname or alias} · 用户: {snapshot.remote_username or '?'} · 延迟 {snapshot.latency_ms}ms")
        if snapshot.gpus:
            for gpu in snapshot.gpus:
                procs = [f"{p.user}:{p.used_memory_mib and int(p.used_memory_mib)}M" for p in gpu.processes]
                print(
                    f"  GPU{gpu.index} {gpu.name}: util {fmt_pct(gpu.gpu_utilization)} · "
                    f"mem {fmt_mem_pair(gpu.memory_used_mib, gpu.memory_total_mib)} · "
                    f"temp {fmt_temp(gpu.temperature_c)} · power {fmt_power(gpu.power_draw_w, gpu.power_limit_w)}"
                    + (f" · procs [{', '.join(procs)}]" if procs else " · idle")
                )
        slurm = snapshot.slurm
        if slurm:
            print(f"Slurm 集群: {len(slurm.nodes)} 节点 / {len(slurm.partitions)} 分区 / {len(slurm.jobs)} 作业")
            for part in slurm.partitions:
                print(
                    f"  分区 {part.name}{'*' if part.is_default else ''}: "
                    f"GPU {part.total_gpus} 总 / {part.allocated_gpus} 已用 / {part.free_gpus} 空闲"
                )
            for job in slurm.jobs[:10]:
                mine = " (我的)" if job.is_owned_by(slurm.current_user) else ""
                print(f"  作业 {job.job_id} {job.user}{mine} {job.state.short_label(job.raw_state)} GPUs={job.gpu_count} {job.reason}")
        return 0

    # Own control directory: closing it must not cut a running TUI's connections.
    with tempfile.TemporaryDirectory(prefix="gtop-", dir="/tmp", ignore_cleanup_errors=True) as control_dir:
        return asyncio.run(_run(control_dir))


def main() -> int:
    arg_parser = argparse.ArgumentParser(
        prog="gtop-tui",
        description="GTop for terminal — SSH GPU / Slurm 实时监控（macOS GTop 的 Linux 版）",
    )
    arg_parser.add_argument("--version", action="version", version=f"gtop-tui {__version__}")
    sub = arg_parser.add_subparsers(dest="command")

    probe = sub.add_parser("probe", help="单次探测一台主机并打印结果")
    probe.add_argument("alias")
    probe.add_argument("--config", default="~/.ssh/config")
    probe.add_argument("--timeout", type=float, default=10.0)
    probe.add_argument("--json", action="store_true", help="输出 JSON（格式见 README）")

    hosts = sub.add_parser("hosts", help="列出 ~/.ssh/config 解析出的主机")
    hosts.add_argument("--config", default="~/.ssh/config")
    hosts.add_argument("--json", action="store_true", help="输出 JSON（格式见 README）")

    wait = sub.add_parser(
        "wait",
        help="等到某台主机有足够的空闲 GPU，再输出 CUDA_VISIBLE_DEVICES",
        description="等到某台主机连续两次采样都有足够的空闲 GPU，输出 CUDA_VISIBLE_DEVICES 后退出。"
                    "只连接命令行里写明的主机；不会占用或预留 GPU。",
        epilog="退出码：0 等到了；1 所有主机都无法采集；2 参数错误；124 超时；130 / 143 被中断。",
    )
    wait.add_argument("hosts", nargs="+", metavar="alias", help="SSH 主机别名，可写多个，任一台满足即可")
    wait.add_argument("-n", "--gpus", type=positive_int, default=1, metavar="N", help="同一台主机上需要的 GPU 数（默认 1）")
    wait.add_argument("--model", default="", help="只算型号包含这段文字的 GPU，如 4090、a100")
    wait.add_argument("--timeout", type=duration, default=None, metavar="T", help="最长等待时间：秒数或 30m / 8h（默认一直等）")
    wait.add_argument("--config", default="~/.ssh/config")

    args = arg_parser.parse_args()
    if args.command == "probe":
        return _print_probe(args.alias, args.config, args.timeout, args.json)
    if args.command == "hosts":
        return _print_host_list(args.config, args.json)
    if args.command == "wait":
        return run_wait(args)

    app = GTopApp()
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
