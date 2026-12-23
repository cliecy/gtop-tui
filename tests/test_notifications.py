"""Free GPU watch and job notices in the store and the TUI, plus fixed bugs around them."""
from __future__ import annotations

import asyncio
import os
import time

import pytest

from gtop import desktop_notify
from gtop.app import GTopApp
from gtop.models import AppSettings, ManualHostOverride
from gtop.render import make_bar
from gtop.settings_store import SettingsStore
from gtop.slurm import SlurmParser
from gtop.ssh_client import SSHClient, SSHClientError
from gtop.store import ClusterMonitorStore
from gtop.watch import GPUWatch

from test_watch import cluster, gpu, job, queue, sample

CONFIG = "Host box-a box-b\n    HostName 127.0.0.1\n"


class ScriptedClient(SSHClient):
    """Answers each poll with whatever `answers[alias]` holds right now."""

    def __init__(self):
        super().__init__()
        self.answers = {}
        self.polled = []
        self.closed = []

    async def poll_host(self, alias, ssh_config_path, timeout_seconds):
        self.polled.append(alias)
        answer = self.answers.get(alias)
        if isinstance(answer, asyncio.Event):
            await answer.wait()
            answer = sample(gpu(0))
        if answer is None:
            raise SSHClientError(SSHClientError.TIMEOUT)
        return answer

    async def aclose_control_master(self, alias, ssh_config_path):
        self.closed.append(alias)


def make_store(tmp_path, selected=("box-a",), **settings):
    config = tmp_path / "ssh_config"
    config.write_text(CONFIG, encoding="utf-8")
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(AppSettings(
        ssh_config_path=str(config),
        refresh_interval_seconds=60,
        manual_overrides={a: ManualHostOverride.force_enable for a in selected},
        **settings,
    ))
    return ClusterMonitorStore(settings_store=settings_store, ssh_client=ScriptedClient())


class TestStore:
    def test_watch_fires_once_and_only_on_monitored_hosts(self, tmp_path):
        store = make_store(tmp_path)
        store.ssh_client.answers = {"box-a": sample(gpu(0)), "box-b": sample(gpu(0))}
        hits = []
        store.on_gpu_watch_hit = hits.append

        async def scenario():
            store.start_gpu_watch(GPUWatch())
            for _ in range(5):
                await store.refresh_all_now()

        asyncio.run(scenario())
        assert [h.place for h in hits] == ["box-a"]
        assert store.gpu_watch is None
        assert set(store.ssh_client.polled) == {"box-a"}

    def test_failure_between_samples(self, tmp_path):
        store = make_store(tmp_path)
        hits = []
        store.on_gpu_watch_hit = hits.append

        async def scenario():
            store.start_gpu_watch(GPUWatch())
            for answer in (sample(gpu(0)), None, sample(gpu(0))):
                store.ssh_client.answers["box-a"] = answer
                await store.refresh_all_now()
            assert not hits
            await store.refresh_all_now()

        asyncio.run(scenario())
        assert len(hits) == 1

    def test_job_notices_follow_the_setting(self, tmp_path):
        store = make_store(tmp_path)
        seen = []
        store.on_job_changes = lambda alias, c: seen.append(
            (alias, [j.job_id for j in c.started], [j.job_id for j in c.ended]))

        async def poll(*jobs):
            store.ssh_client.answers["box-a"] = sample(slurm=queue(*jobs))
            await store.refresh_all_now()

        async def scenario():
            await poll(job("1"), job("2", "PENDING"), job("3"))
            await poll(job("2", "PENDING"), job("3"))
            assert not seen, "off by default"
            store.settings.slurm_job_notifications = True
            await poll(job("2"), job("3"))
            store.ssh_client.answers["box-a"] = None
            await store.refresh_all_now()
            await poll(job("2"))       # reconnected: baseline only
            await poll()

        asyncio.run(scenario())
        assert seen == [("box-a", ["2"], []), ("box-a", [], ["2"])]

    def test_setting_round_trip_and_old_files(self):
        old = AppSettings().to_dict()
        del old["slurmJobNotifications"]
        assert AppSettings.from_dict(old).slurm_job_notifications is False
        on = AppSettings(slurm_job_notifications=True)
        assert AppSettings.from_dict(on.to_dict()).slurm_job_notifications is True

    def test_unselecting_closes_the_connection(self, tmp_path):
        """README: 取消勾选立即断开. A host selected by hand has no rule behind it."""
        store = make_store(tmp_path)

        async def scenario():
            store.set_host_selected("box-a", False)
            await asyncio.sleep(0.01)

        asyncio.run(scenario())
        assert store.ssh_client.closed == ["box-a"]

    def test_probe_finishing_after_unselect_is_dropped(self, tmp_path):
        store = make_store(tmp_path)

        async def scenario():
            gate = store.ssh_client.answers["box-a"] = asyncio.Event()
            poll = asyncio.ensure_future(store.refresh_all_now())
            await asyncio.sleep(0.01)
            store.set_host_selected("box-a", False)
            await asyncio.sleep(0.01)
            store.ssh_client.closed.clear()
            gate.set()
            await poll

        asyncio.run(scenario())
        assert store.host_states["box-a"].status.tag == "idle"
        assert store.host_states["box-a"].gpus == []
        assert store.ssh_client.closed == ["box-a"], "the late probe may have reconnected"


def run_app(tmp_path, scenario, **kwargs):
    store = make_store(tmp_path, **kwargs)
    app = GTopApp(store=store)

    async def inner():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await scenario(app, store, pilot)

    asyncio.run(inner())


def notices(app):
    return [(n.title, n.message) for n in app._notifications]


class TestTUI:
    def test_watch_dialog_to_notice(self, tmp_path):
        async def scenario(app, store, pilot):
            await pilot.press("w")
            await pilot.press("backspace", "2", "enter")
            assert store.gpu_watch == GPUWatch(count=2)
            app._tick()
            assert "等待 2 张空卡" in str(app.query_one("#status-bar").content)
            store.ssh_client.answers["box-a"] = sample(gpu(0), gpu(1, 99), gpu(3))
            await store.refresh_all_now()
            await store.refresh_all_now()
            assert ("有空闲 GPU 了", "box-a 空闲 2 张\nCUDA_VISIBLE_DEVICES=0,3") in notices(app)
            assert store.gpu_watch is None
            await pilot.press("escape")
            assert not notices(app)

        run_app(tmp_path, scenario)

    def test_dialog_validates_and_cancels(self, tmp_path):
        async def scenario(app, store, pilot):
            await pilot.press("w")
            screen = app.screen
            message = screen.query_one("#watch-message")
            await pilot.press("backspace", "0", "enter")
            assert message.has_class("invalid") and app.screen is screen
            await pilot.press("backspace", "1", "tab", *"box-b", "enter")
            assert "box-b" in str(message.content), "a host that is not selected cannot be watched"
            await pilot.press("escape")
            await pilot.pause()
            assert app.screen is not screen and store.gpu_watch is None

            await pilot.press("w", "tab", *"BOX-A", "tab", *"q100", "enter")
            assert store.gpu_watch == GPUWatch(hosts=("box-a",), model="q100")
            await pilot.press("w")
            assert store.gpu_watch is None
            assert set(store.ssh_client.polled) <= {"box-a"}

        run_app(tmp_path, scenario)

    def test_nothing_selected(self, tmp_path):
        async def scenario(app, store, pilot):
            screen = app.screen
            await pilot.press("w")
            assert app.screen is screen and notices(app)

        run_app(tmp_path, scenario, selected=())

    def test_job_notice_text_and_toggle(self, tmp_path):
        async def scenario(app, store, pilot):
            await pilot.press("n")
            assert not store.settings.slurm_job_notifications, "only offered in the Slurm view"
            await pilot.press("5", "n")
            assert SettingsStore(tmp_path / "settings.json").load().slurm_job_notifications
            app.clear_notifications()

            many = [job(str(i), name="a[red]b") for i in range(1, 6)]
            for jobs in (many, []):
                store.ssh_client.answers["box-a"] = sample(slurm=queue(*jobs))
                await store.refresh_all_now()
            await pilot.pause()
            [(title, message)] = notices(app)
            assert title == "作业已结束"
            assert message.replace("\\[", "[") == "box-a：1 a[red]b、2 a[red]b、3 a[red]b 等 5 个"

        run_app(tmp_path, scenario)

    def test_my_jobs_use_the_user_name_of_their_own_cluster(self, tmp_path, load_fixture):
        async def scenario(app, store, pilot):
            first, second = cluster(load_fixture), cluster(load_fixture)
            second.slurm.current_user = "alice"
            store.ssh_client.answers = {"box-a": first, "box-b": second}
            await store.refresh_all_now()
            await pilot.press("5")
            app._tick()
            table = app.query_one("#table-slurm-jobs")
            assert str(table.get_row("box-a::10024")[0].style) == ""
            assert "cyan" in str(table.get_row("box-b::10024")[0].style)
            assert str(table.get_row("box-b::10023")[0].style) == ""

        run_app(tmp_path, scenario, selected=("box-a", "box-b"))


    def test_columns_grow_with_their_content(self, tmp_path):
        async def scenario(app, store, pilot):
            app.action_show_view("overview")
            app._tick()
            store.ssh_client.answers["box-a"] = sample(gpu(0, mem=21000))
            await store.refresh_all_now()
            app._tick()
            await pilot.pause()
            table = app.query_one("#table-host-summary")
            memory = list(table.columns.values())[5]
            assert memory.get_render_width(table) >= len("20.5G / 24.0G")

        run_app(tmp_path, scenario)


    def test_callbacks_during_shutdown(self, tmp_path, monkeypatch):
        """Textual removes the widgets before our timer and poller stop: a refresh
        or a notice in between must do nothing."""
        store = make_store(tmp_path)
        app = GTopApp(store=store)
        seen = []
        monkeypatch.setattr(app, "bell", lambda: seen.append("bell"))
        stop_store = store.shutdown

        async def late_callbacks():     # awaited by on_unmount, which is inside that gap
            assert not app.query("#status-bar")
            for late in (app._tick, lambda: app._alert("title", "message")):
                try:
                    late()
                except Exception as exc:  # noqa: BLE001 — on_unmount would swallow it
                    seen.append(exc)
            seen.append("done")
            await stop_store()

        monkeypatch.setattr(store, "shutdown", late_callbacks)

        async def scenario():
            async with app.run_test() as pilot:
                await pilot.pause()

        asyncio.run(scenario())
        assert seen == ["done"]


class TestDesktop:
    def test_terminal_sequence(self):
        assert desktop_notify.terminal_sequence("t", "b", {"TERM_PROGRAM": "ghostty"}) == "\x1b]9;t: b\x07"
        assert desktop_notify.terminal_sequence("t", "b", {"TERM_PROGRAM": "Apple_Terminal"}) is None
        assert desktop_notify.terminal_sequence("t", "b", {"TERM_PROGRAM": "ghostty", "TMUX": "x"}) is None
        evil = desktop_notify.terminal_sequence("t", "a\x07\x1b]52;c;eA==\x07\nb", {"TERM": "xterm-kitty"})
        assert evil.count("\x1b") == 1 and evil.count("\x07") == 1

    def test_system_command(self, monkeypatch):
        monkeypatch.setattr("gtop.desktop_notify.shutil.which", lambda name: f"/bin/{name}")
        command = desktop_notify.system_command
        mac = command("t", 'x" & quit', {}, "darwin")
        assert mac[-2:] == ["t", 'x" & quit']
        assert command("t", "b", {"SSH_CONNECTION": "x"}, "darwin") is None
        assert command("t", "b", {}, "linux") is None
        assert command("t", "<b>", {"DISPLAY": ":0"}, "linux")[-2:] == ["t", "&lt;b&gt;"]

    def test_send_starts_the_command(self, monkeypatch):
        started = []
        monkeypatch.setattr("gtop.desktop_notify.terminal_sequence", lambda *a: None)
        monkeypatch.setattr("gtop.desktop_notify.system_command", lambda *a: ["notify"])
        monkeypatch.setattr("gtop.desktop_notify.Popen", lambda cmd, **kw: started.append(cmd))
        desktop_notify.send("t", "b", lambda text: None)
        assert started == [["notify"]]


class TestFixedBugs:
    @pytest.mark.parametrize("pct, text", [(1, "  1%"), (0.8, "  1%"), (0, "  0%"), (50, " 50%"), (100, "100%")])
    def test_bar_reads_percent(self, pct, text):
        """1% utilization used to be drawn as a full bar, 0.8% as 80%."""
        assert make_bar(pct).plain.endswith(text)

    def test_starting_a_client_keeps_files_of_a_running_one(self):
        client = SSHClient()
        fresh, stale = (os.path.join(client.io_dir, n) for n in ("out-fresh", "out-stale"))
        for path in (fresh, stale):
            open(path, "w").close()
        os.utime(stale, (time.time() - 7200,) * 2)
        SSHClient()
        assert os.path.exists(fresh) and not os.path.exists(stale)

    def test_cut_off_output_is_a_failed_sample(self, fake_ssh, load_fixture):
        text = load_fixture("slurm_login_full.txt")
        fake_ssh.host("login", text[:text.index("10023|")])
        with pytest.raises(SSHClientError, match="不完整"):
            asyncio.run(SSHClient().poll_host("login", "/nonexistent", 5))

    def test_node_that_does_not_respond_has_no_free_gpus(self):
        lines = ["n1|gpu|idle*|gpu:a100:4|0/8/0/8|1000|0", "n2|gpu|idle|gpu:a100:4|0/8/0/8|1000|0"]
        slurm = SlurmParser().parse("me", [], lines, [], [], [])
        assert [(n.name, n.free_gpus) for n in slurm.nodes] == [("n1", 0), ("n2", 4)]

    def test_sinfo_fallback_knows_gpu_types(self, load_fixture):
        slurm = cluster(load_fixture, "slurm_sinfo_v1_fallback.txt").slurm
        assert slurm.partitions[0].gpu_types == ["V100"]
