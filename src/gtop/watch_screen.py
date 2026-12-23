"""The small dialog behind `w`: how many GPUs, where, which model."""
from __future__ import annotations

import re

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.suggester import SuggestFromList
from textual.widgets import Input, Label

from .watch import GPUWatch


class WatchScreen(ModalScreen):
    """Dismisses with a GPUWatch, or None when cancelled."""

    CSS = """
    WatchScreen {
        align: center middle;
    }
    #watch-dialog {
        width: 60;
        max-width: 95%;
        height: auto;
        padding: 1 2;
        border: round $accent;
        background: $surface;
    }
    #watch-dialog Horizontal {
        height: 1;
        margin-bottom: 1;
    }
    #watch-dialog Label {
        width: 6;
    }
    #watch-dialog Input {
        width: 1fr;
        height: 1;
        border: none;
        padding: 0 1;
    }
    #watch-dialog #watch-message {
        width: 100%;
        color: $text-muted;
    }
    #watch-dialog #watch-message.invalid {
        color: $error;
    }
    """

    BINDINGS = [("escape", "cancel", "取消")]

    def __init__(self, monitored: list[str]):
        super().__init__()
        self._monitored = monitored

    def compose(self) -> ComposeResult:
        with Vertical(id="watch-dialog") as dialog:
            dialog.border_title = "等待空闲 GPU"
            dialog.border_subtitle = "Enter 开始 · Esc 取消"
            with Horizontal():
                yield Label("数量")
                yield Input("1", id="watch-count")
            with Horizontal():
                yield Label("主机")
                yield Input(
                    placeholder="全部已勾选主机，或用逗号分隔别名",
                    suggester=SuggestFromList(self._monitored, case_sensitive=False),
                    id="watch-hosts",
                )
            with Horizontal():
                yield Label("型号")
                yield Input(placeholder="不限，或如 4090、a100", id="watch-model")
            yield Label("同一台主机够数时通知一次，不会占用 GPU", id="watch-message")

    def on_mount(self) -> None:
        self.query_one("#watch-count", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_input_submitted(self) -> None:
        count = self.query_one("#watch-count", Input).value.strip()
        if not count.isdecimal() or int(count) < 1:
            self._reject("#watch-count", "数量必须是大于 0 的整数")
            return
        by_name = {alias.lower(): alias for alias in self._monitored}
        names = [n for n in re.split(r"[,，\s]+", self.query_one("#watch-hosts", Input).value) if n]
        by_name.update((alias, alias) for alias in self._monitored)     # exact spelling wins
        hosts = [by_name.get(n) or by_name.get(n.lower()) for n in names]
        unknown = [n for n, host in zip(names, hosts) if host is None]
        if unknown:
            self._reject("#watch-hosts", f"未勾选的主机：{'、'.join(unknown)}")
            return
        self.dismiss(GPUWatch(
            count=int(count),
            hosts=tuple(dict.fromkeys(hosts)),
            model=self.query_one("#watch-model", Input).value.strip(),
        ))

    def _reject(self, field: str, message: str) -> None:
        label = self.query_one("#watch-message", Label)
        label.update(message.replace("[", "\\["))
        label.add_class("invalid")
        self.query_one(field, Input).focus()
