"""TUI smoke tests on the Textual harness (advisor's acceptance path):

- mount with two virtual hosts, nothing monitored (no SSH ever spawned)
- switch through all five views, assert visibility & focus
- space toggles a host in the picker; a fake SSH client takes it online
- reconcile handles: reorder, row removal, style-only cell updates
- quit -> awaitable shutdown completes
"""
from __future__ import annotations

import asyncio

from rich.text import Text

from gtop.app import GTopApp
from gtop.models import AppSettings, GPUMetric, GPUProcess, GPUProcessType, HostPollSnapshot
from gtop.settings_store import SettingsStore
from gtop.ssh_client import SSHClient
from gtop.store import ClusterMonitorStore

SSH_CONFIG = """# @group: 测试集群
Host speed-test-a speed-test-b
    HostName 127.0.0.1
    User tester
"""


def _fake_gpu(index: int = 0, util: float = 42.0) -> GPUMetric:
    return GPUMetric(
        index=index,
        uuid=f"GPU-fake-{index:04d}",
        name="NVIDIA GeForce RTX 4090",
        driver_version="555.42.02",
        gpu_utilization=util,
        memory_utilization=10,
        memory_used_mib=1024,
        memory_total_mib=24564,
        temperature_c=45,
        power_draw_w=120,
        power_limit_w=450,
        fan_speed_percent=30,
        pstate="P2",
        processes=[
            GPUProcess(
                gpu_uuid=f"GPU-fake-{index:04d}",
                gpu_index=index,
                pid=4242,
                type=GPUProcessType.compute,
                user="tester",
                process_name="/usr/bin/python3",
                command_line="python3 train.py --fake",
                used_memory_mib=960,
                elapsed_time="01:23:45",
            )
        ],
    )


class FakeSSHClient(SSHClient):
    """Inherits the temp-file/ControlMaster scaffolding but never runs ssh."""

    async def poll_host(self, alias: str, ssh_config_path: str, timeout_seconds: float):
        await asyncio.sleep(0.01)
        return HostPollSnapshot(
            remote_hostname=f"{alias}-remote",
            remote_username="tester",
            gpus=[_fake_gpu(0), _fake_gpu(1, util=5.0)],
            slurm=None,
            latency_ms=3,
            timestamp=asyncio.get_running_loop().time(),
        )


def _make_app(tmp_path) -> GTopApp:
    config_path = tmp_path / "ssh_config"
    config_path.write_text(SSH_CONFIG, encoding="utf-8")
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings = AppSettings(ssh_config_path=str(config_path))
    settings_store.save(settings)

    store = ClusterMonitorStore(
        settings_store=settings_store,
        ssh_client=FakeSSHClient(),
    )
    # Guaranteed non-empty host list for the assertions below
    assert [h.alias for h in store.all_hosts] == ["speed-test-a", "speed-test-b"]
    assert not any(s.is_monitored for s in store.host_states.values())
    return GTopApp(store=store)


async def _scenario(tmp_path) -> None:
    app = _make_app(tmp_path)
    store = app.store

    async with app.run_test(size=(120, 40)) as pilot:
        # 1) Default view is the picker when nothing is selected
        assert app.current_view == "picker"
        assert not app.query_one("#view-picker").has_class("hidden")
        assert app.query_one("#view-overview").has_class("hidden")
        assert app.query_one("#view-slurm").has_class("hidden")
        assert app.focused is not None and app.focused.id == "table-hosts"

        hosts_table = app.query_one("#table-hosts")
        assert hosts_table.row_count == 2

        # 2) Cycle through all five views; exactly one visible, focus follows
        for key, view, table_id in [
            ("2", "overview", "table-gpus"),
            ("3", "idle", "table-idle"),
            ("4", "processes", "table-processes"),
            ("5", "slurm", "table-slurm-nodes"),
            ("1", "picker", "table-hosts"),
        ]:
            await pilot.press(key)
            assert app.current_view == view, f"key {key} should switch to {view}"
            visible = [v for v in ("picker", "overview", "idle", "processes", "slurm") if not app.query_one(f"#view-{v}").has_class("hidden")]
            assert visible == [view], f"only {view} should be visible, got {visible}"
            assert app.focused is not None and app.focused.id == table_id

        # 3) Space toggles the host under the cursor exactly once
        await pilot.press("space")
        assert store.host_states["speed-test-a"].is_monitored
        # give the fake probe a beat, then force a render tick
        await pilot.pause()
        await asyncio.sleep(0.15)
        await pilot.pause()
        app._tick()
        await pilot.pause()
        assert store.host_states["speed-test-a"].status.is_online

        # 4) Switch to overview and force render — two fake GPUs appear
        await pilot.press("2")
        app._tick()
        await pilot.pause()
        gpu_table = app.query_one("#table-gpus")
        assert gpu_table.row_count == 2
        app._tick()  # steady state: key set unchanged -> pure cell updates
        await pilot.pause()
        assert gpu_table.row_count == 2

        # 5) Reconcile: reorder rebuilds in the new order, cursor restored by key
        wanted_b_a = {
            "speed-test-b": [Text("b")],
            "speed-test-a": [Text("a")],
        }
        app._cache.pop("table-hosts", None)
        app._reconcile_table("table-hosts", wanted_b_a)
        order = [rk.value for rk in app.query_one("#table-hosts").rows]
        assert order == ["speed-test-b", "speed-test-a"]

        # 6) Style-only updates must not be swallowed by plain-text caching
        app._reconcile_table("table-hosts", {
            "speed-test-b": [Text("b", "red")],
            "speed-test-a": [Text("a", "red")],
        })
        token = app._cache["table-hosts"]["speed-test-b"][0]
        assert token[0] == "b" and "red" in token[1]
        style_cell = app.query_one("#table-hosts").get_row("speed-test-b")[0]
        assert style_cell.style == "red"

        # 7) Row removal via key-set change
        app._reconcile_table("table-hosts", {"speed-test-a": [Text("a")]})
        assert [rk.value for rk in app.query_one("#table-hosts").rows] == ["speed-test-a"]

        # 8) Unselect -> GPU matrix empties on next render
        await pilot.press("1")
        await pilot.press("space")  # cursor still on row 1 == speed-test-a
        assert not store.host_states["speed-test-a"].is_monitored
        await pilot.press("2")
        app._tick()
        await pilot.pause()
        assert app.query_one("#table-gpus").row_count == 0

        # 9) Quit: awaitable shutdown completes before loop teardown
        await pilot.press("q")

    assert store._poll_task is None, "shutdown() must cancel the poll loop"


def test_tui_full_scenario(tmp_path):
    asyncio.run(_scenario(tmp_path))


def test_reconcile_token_includes_style(tmp_path):
    """_cell_token must serialize style, not just plain text."""

    async def _inner():
        app = _make_app(tmp_path)
        async with app.run_test(size=(80, 24)):
            tok_red = app._cell_token(Text("x", "red"))
            tok_green = app._cell_token(Text("x", "green"))
            assert tok_red[0] == tok_green[0] == "x"
            assert tok_red[1] != tok_green[1]
            plain = app._cell_token("plain-string")
            assert plain == ("plain-string", "")

    asyncio.run(_inner())
