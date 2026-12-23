"""`wait`, `probe` and `hosts` as a script sees them, against a fake ssh."""
import argparse
import json
import re
import signal
import subprocess
import sys
import time

import pytest

from gtop.wait import duration, positive_int

FREE = "0, GPU-a, NVIDIA A100-SXM4-80GB, 550.1, 0, 0, 4, 81559, 30, 60.0, 400.0, [N/A], P0"
BUSY = "1, GPU-b, NVIDIA GeForce RTX 4090, 550.1, 97, 60, 20000, 24564, 70, 400.0, 450.0, 40, P2"
PROCS = "GPU-b, 4242, python3, 19000"
CONFIG = """# @group: lab
Host box-a box-b
    HostName 127.0.0.1
    User tester
Host login
    HostName 127.0.0.2
    Port 2222
"""


def smi(*gpus):
    return "\n".join([
        "__GTOP_META__", "box", "__GTOP_USER__", "tester", "__GTOP_GPUS__", *gpus,
        "__GTOP_PROCS__", PROCS, "__GTOP_GPROCS__", "__GTOP_PS__",
        "4242 tester 01:02:03 python3 train.py", "__GTOP_END__", "",
    ])


@pytest.fixture
def cli(tmp_path, fake_ssh):
    config = tmp_path / "ssh_config"
    config.write_text(CONFIG, encoding="utf-8")

    def command(name, *args):
        # Same code, shorter pauses between samples
        # (a test run started in the background would pass on an ignored Ctrl-C)
        code = ("import signal; signal.signal(signal.SIGINT, signal.default_int_handler); "
                "import sys, gtop.wait as w; w.INTERVAL_SECONDS = w.CONFIRM_SECONDS = 0.05; "
                "from gtop.app import main; sys.exit(main())")
        return [sys.executable, "-c", code, name, *args, "--config", str(config)]

    def run(name, *args):
        return subprocess.run(command(name, *args), capture_output=True, text=True, timeout=30)

    run.command = command
    return run


def probed(fake_ssh):
    return [c for c in fake_ssh.calls if " -O " not in c]


class TestWait:
    def test_prints_assignments_for_the_shell(self, cli, fake_ssh):
        fake_ssh.host("box-a", smi(FREE, BUSY))
        result = cli("wait", "box-a")
        assert result.returncode == 0, result.stderr
        assert result.stdout == "CUDA_VISIBLE_DEVICES=0\nGTOP_HOST=box-a\n"
        assert "box-a" in result.stderr
        assert len(probed(fake_ssh)) == 2

    def test_connects_only_to_named_hosts(self, cli, fake_ssh):
        fake_ssh.host("box-a", smi(BUSY))
        fake_ssh.host("box-b", smi(FREE))
        assert cli("wait", "box-a", "--timeout", "0.6").returncode == 124
        assert probed(fake_ssh)
        assert not any("box-b" in c or "login" in c for c in fake_ssh.calls)

    def test_timeout(self, cli, fake_ssh):
        fake_ssh.host("box-a", smi(FREE, BUSY))
        result = cli("wait", "box-a", "-n", "2", "--timeout", "0.6s")
        assert (result.returncode, result.stdout) == (124, "")
        assert "空闲 1，需要 2" in result.stderr

    def test_model(self, cli, fake_ssh):
        fake_ssh.host("box-a", smi(FREE, BUSY))
        assert cli("wait", "box-a", "--model", "4090", "--timeout", "0.6").returncode == 124
        assert cli("wait", "box-a", "--model", "a100").returncode == 0

    def test_all_hosts_failing_is_an_error(self, cli, fake_ssh):
        result = cli("wait", "box-a", "box-b")
        assert (result.returncode, result.stdout) == (1, "")
        assert "Connection refused" in result.stderr

    def test_one_failing_host_does_not_stop_the_wait(self, cli, fake_ssh):
        fake_ssh.host("box-b", smi(BUSY))
        assert cli("wait", "box-a", "box-b", "--timeout", "1.5").returncode == 124
        fake_ssh.host("box-b", smi(FREE))
        assert "GTOP_HOST=box-b" in cli("wait", "box-a", "box-b").stdout

    def test_slurm_node(self, cli, fake_ssh, load_fixture):
        fake_ssh.host("login", load_fixture("slurm_login_full.txt"))
        result = cli("wait", "login", "-n", "2", "--model", "h100")
        assert result.returncode == 0, result.stderr
        assert result.stdout == (
            "GTOP_HOST=login\nGTOP_NODE=gpu-01\n"
            "GTOP_SRUN='srun -p gpu -w gpu-01 --gres=gpu:2 --pty bash'\n"
        )

    def test_bad_arguments(self, cli):
        assert cli("wait").returncode == 2
        assert cli("wait", "box-a", "-n", "0").returncode == 2
        assert cli("wait", "box-a", "--timeout", "soon").returncode == 2

    @pytest.mark.parametrize("sig, code", [(signal.SIGTERM, 143), (signal.SIGINT, 130)])
    def test_interrupted_cleans_up(self, cli, fake_ssh, sig, code):
        fake_ssh.host("box-a", smi(BUSY))
        process = subprocess.Popen(
            cli.command("wait", "box-a"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 20
        while not probed(fake_ssh) and time.time() < deadline:
            time.sleep(0.05)
        time.sleep(0.2)
        process.send_signal(sig)
        out, err = process.communicate(timeout=20)
        assert (process.returncode, out) == (code, "")
        assert "Traceback" not in err
        control_dir = re.search(r"ControlPath=(\S+)/%C", probed(fake_ssh)[0]).group(1)
        assert subprocess.run(["test", "-e", control_dir]).returncode == 1


def test_duration_and_count():
    assert [duration(t) for t in ("90", "90s", "30m", "1.5h")] == [90, 90, 1800, 5400]
    for bad in ("", "h", "0", "-5", "nan", "inf", "1d"):
        with pytest.raises(argparse.ArgumentTypeError):
            duration(bad)
    with pytest.raises((argparse.ArgumentTypeError, ValueError)):
        positive_int("0")


class TestJSON:
    def test_probe(self, cli, fake_ssh):
        fake_ssh.host("box-a", smi(FREE, BUSY))
        result = cli("probe", "box-a", "--json")
        assert result.returncode == 0, result.stderr
        data = json.loads(result.stdout)
        assert list(data) == [
            "schema", "alias", "remote_hostname", "remote_user", "timestamp", "latency_ms", "gpus", "slurm"]
        assert (data["schema"], data["alias"], data["slurm"]) == (1, "box-a", None)
        free, busy = data["gpus"]
        assert (free["idle"], free["fan_percent"], free["processes"]) == (True, None, [])
        assert (busy["idle"], busy["utilization_percent"], busy["memory_total_mib"]) == (False, 97, 24564)
        assert busy["processes"] == [{
            "pid": 4242, "type": "compute", "user": "tester", "command": "python3 train.py",
            "memory_used_mib": 19000, "elapsed": "01:02:03",
        }]

    def test_probe_slurm(self, cli, fake_ssh, load_fixture):
        text = load_fixture("slurm_login_full.txt")
        fake_ssh.host("login", text)
        slurm = json.loads(cli("probe", "login", "--json").stdout)["slurm"]
        assert [(n["name"], n["gpus_free"]) for n in slurm["nodes"]] == [("gpu-01", 4), ("gpu-02", 8), ("gpu-03", 0)]
        assert slurm["partitions"][0]["name"] in ("gpu", "a100")
        assert (slurm["jobs"][0]["id"], slurm["jobs"][0]["mine"]) == ("10023", True)

        fake_ssh.host("login", text[:text.index("10023|")] + "__GTOP_SLURM_JOBS_FAILED__\n__GTOP_END__\n")
        assert json.loads(cli("probe", "login", "--json").stdout)["slurm"]["jobs"] is None

    def test_probe_failure_leaves_stdout_empty(self, cli, fake_ssh):
        result = cli("probe", "box-a", "--json")
        assert (result.returncode, result.stdout) == (1, "")

    def test_hosts(self, cli, fake_ssh):
        data = json.loads(cli("hosts", "--json").stdout)
        assert data["schema"] == 1
        assert [h["alias"] for h in data["hosts"]] == ["box-a", "box-b", "login"]
        assert data["hosts"][0]["group"] == "lab"
        assert data["hosts"][0]["monitored"] is False
        assert data["hosts"][2]["port"] == 2222
        assert not fake_ssh.calls

    def test_text_output_is_unchanged(self, cli, fake_ssh):
        fake_ssh.host("box-a", smi(FREE))
        out = cli("probe", "box-a").stdout
        assert out.startswith("主机: box · 用户: tester · 延迟 ")
        assert "GPU0 NVIDIA A100-SXM4-80GB: util 0% · mem 4M / 79.6G" in out
        assert cli("hosts").stdout.startswith("别名")
