"""Free GPU watch and Slurm job notices: the decision rules."""
import pytest

from gtop.models import GPUMetric, GPUProcess, GPUProcessType, HostPollSnapshot, IdleThreshold
from gtop.nvidia_smi import NvidiaSMIParser
from gtop.slurm import SlurmClusterSnapshot, SlurmJobMetric, SlurmParser, _classify_job_state
from gtop.watch import FreeGPUWatcher, GPUWatch, SlurmJobTracker, model_matches

IDLE = IdleThreshold()


def gpu(index, util=0.0, name="NVIDIA GeForce RTX 4090", mem=10.0, processes=()):
    return GPUMetric(
        index=index, uuid=f"GPU-{index}", name=name, driver_version="1",
        gpu_utilization=util, memory_used_mib=mem, memory_total_mib=24564,
        processes=list(processes),
    )


def sample(*gpus, slurm=None):
    return HostPollSnapshot(gpus=list(gpus), latency_ms=1, slurm=slurm)


def cluster(load_fixture, name="slurm_login_full.txt", replace=()):
    text = load_fixture(name)
    for old, new in replace:
        assert old in text
        text = text.replace(old, new)
    return sample(slurm=NvidiaSMIParser().parse(text).slurm)


class TestFreeGPUWatch:
    def test_needs_two_samples_in_a_row(self):
        watcher = FreeGPUWatcher(GPUWatch(count=2))
        free, busy = sample(gpu(0), gpu(1), gpu(2, 99)), sample(gpu(0), gpu(1, 99), gpu(2, 99))
        assert watcher.observe("a", free, IDLE) is None
        assert watcher.is_confirming("a")
        assert watcher.observe("a", busy, IDLE) is None
        assert not watcher.is_confirming("a")
        assert watcher.observe("a", free, IDLE) is None
        hit = watcher.observe("a", free, IDLE)
        assert (hit.place, hit.cuda_visible_devices, hit.srun_command) == ("a", "0,1", None)

    def test_failed_sample_breaks_the_streak(self):
        watcher = FreeGPUWatcher(GPUWatch())
        assert watcher.observe("a", sample(gpu(0)), IDLE) is None
        watcher.sample_failed("a")
        assert watcher.observe("a", sample(gpu(0)), IDLE) is None
        assert watcher.observe("a", sample(gpu(0)), IDLE) is not None

    def test_hosts_do_not_add_up(self):
        watcher = FreeGPUWatcher(GPUWatch(count=2))
        for _ in range(3):
            assert watcher.observe("a", sample(gpu(0)), IDLE) is None
            assert watcher.observe("b", sample(gpu(0)), IDLE) is None

    def test_samples_of_two_hosts_do_not_confirm_each_other(self):
        watcher = FreeGPUWatcher(GPUWatch())
        assert watcher.observe("a", sample(gpu(0)), IDLE) is None
        assert watcher.observe("b", sample(gpu(0)), IDLE) is None

    def test_only_the_chosen_hosts_and_model(self):
        watcher = FreeGPUWatcher(GPUWatch(hosts=("b",), model="a100"))
        gpus = [gpu(0), gpu(1, name="NVIDIA A100-SXM4-80GB")]
        for _ in range(3):
            assert watcher.observe("a", sample(*gpus), IDLE) is None
        assert watcher.observe("b", sample(*gpus), IDLE) is None
        assert watcher.observe("b", sample(*gpus), IDLE).cuda_visible_devices == "1"

    def test_uses_the_app_idle_rule(self):
        proc = GPUProcess("GPU-0", 0, 1, GPUProcessType.compute, "u", "p", "p")
        strict = IdleThreshold(require_no_processes=True)
        watcher = FreeGPUWatcher(GPUWatch())
        for _ in range(3):
            assert watcher.observe("a", sample(gpu(0, processes=[proc])), strict) is None

    def test_prefers_gpus_idle_in_both_samples(self):
        watcher = FreeGPUWatcher(GPUWatch(count=2))
        watcher.observe("a", sample(gpu(0, 99), gpu(1), gpu(2)), IDLE)
        hit = watcher.observe("a", sample(gpu(0), gpu(1), gpu(2)), IDLE)
        assert hit.cuda_visible_devices == "1,2"
        assert hit.found.free == 3

    def test_slurm_counts_schedulable_gpus_per_node(self, load_fixture):
        login = cluster(load_fixture)       # gpu-01: 4 free, gpu-02: 8 free, gpu-03 drained
        watcher = FreeGPUWatcher(GPUWatch(count=8))
        assert watcher.observe("login", login, IDLE) is None
        hit = watcher.observe("login", login, IDLE)
        assert hit.place == "login → gpu-02"
        assert hit.cuda_visible_devices is None
        assert hit.srun_command == "srun -p gpu -w gpu-02 --gres=gpu:8 --pty bash"

        too_many = FreeGPUWatcher(GPUWatch(count=9))
        h100 = FreeGPUWatcher(GPUWatch(count=5, model="h100"))
        for _ in range(3):
            assert too_many.observe("login", login, IDLE) is None
            assert h100.observe("login", login, IDLE) is None

    def test_slurm_mixed_node_never_overstates_a_model(self):
        line = ("NodeName=n1 State=MIXED Gres=gpu:a100:4,gpu:v100:4 "
                "CfgTRES=gres/gpu=8 AllocTRES=gres/gpu=3")
        slurm = SlurmParser().parse("me", [line], [], [], [], [])
        found = FreeGPUWatcher(GPUWatch(model="a100")).candidates("login", sample(slurm=slurm), IDLE)
        assert [(c.free, c.total) for c in found] == [(1, 4)]

    def test_failed_squeue_is_not_a_sample(self, load_fixture):
        """This cluster shows allocations only through squeue: without it every GPU looks free."""
        text = load_fixture("slurm_scontrol_no_gres_tres.txt")
        head = text[:text.index("90001|")]
        broken = NvidiaSMIParser().parse(
            head + "__GTOP_SLURM_JOBS_V1__\n__GTOP_SLURM_JOBS_FAILED__\n__GTOP_END__\n").slurm
        assert broken.free_gpus > 0 and not broken.jobs_ok
        watcher = FreeGPUWatcher(GPUWatch())
        for _ in range(3):
            assert watcher.observe("login", sample(slurm=broken), IDLE) is None

    def test_slurm_host_that_loses_slurm_does_not_fall_back_to_local_gpus(self, load_fixture):
        watcher = FreeGPUWatcher(GPUWatch(count=20))
        watcher.observe("login", cluster(load_fixture), IDLE)
        watcher.watch = GPUWatch(count=1)
        for _ in range(3):
            assert watcher.observe("login", sample(gpu(0)), IDLE) is None


@pytest.mark.parametrize("name, wanted, expected", [
    ("NVIDIA GeForce RTX 4090", "4090", True),
    ("NVIDIA GeForce RTX 4090", "rtx4090", True),
    ("NVIDIA GeForce RTX 4090", "RTX-4090", True),
    ("NVIDIA GeForce RTX 4090", "409", False),
    ("NVIDIA A100-SXM4-80GB", "a100", True),
    ("NVIDIA A100-SXM4-80GB", "a10", False),
    ("NVIDIA A100 80GB PCIe", "A100", True),
    ("NVIDIA L40S", "l4", False),
    ("RTXA6000", "a6000", True),
    ("GPU", "a100", False),
    ("GPU", "", True),
    ("GPU", "?", False),
])
def test_model_matches(name, wanted, expected):
    assert model_matches(name, wanted) is expected


def job(job_id, state="RUNNING", user="me", name="train"):
    return SlurmJobMetric(
        job_id=job_id, user=user, name=name, partition="gpu", raw_state=state,
        state=_classify_job_state(state), elapsed_time="", time_limit="", node_list_raw="",
        expanded_nodes=[], reason="", gpu_count=1,
    )


def queue(*jobs, ok=True, user="me"):
    return SlurmClusterSnapshot(current_user=user, jobs=list(jobs), jobs_ok=ok)


def ids(changes):
    return [j.job_id for j in changes.started], [j.job_id for j in changes.ended]


class TestJobTracker:
    def test_baseline_start_and_end(self):
        t = SlurmJobTracker()
        assert not t.observe("a", queue(job("1", "PENDING"), job("2")))
        assert ids(t.observe("a", queue(job("1"), job("2")))) == (["1"], [])
        assert ids(t.observe("a", queue(job("1")))) == ([], ["2"])
        assert not t.observe("a", queue(job("1")))
        assert ids(t.observe("a", queue())) == ([], ["1"])
        assert not t.observe("a", queue())

    def test_unknown_queue_keeps_the_previous_one(self):
        t = SlurmJobTracker()
        t.observe("a", queue(job("1")))
        assert not t.observe("a", queue(ok=False))
        assert not t.observe("a", None)
        assert not t.observe("a", queue(user=None))
        assert not t.observe("a", queue(job("1")))
        assert ids(t.observe("a", queue())) == ([], ["1"])

    def test_reconnect_is_a_new_baseline(self):
        t = SlurmJobTracker()
        t.observe("a", queue(job("1", "PENDING"), job("2")))
        t.forget("a")
        assert not t.observe("a", queue(job("1")))

    def test_only_my_jobs(self):
        t = SlurmJobTracker()
        t.observe("a", queue(job("1", "PENDING", user="other"), job("2", user="other")))
        assert not t.observe("a", queue(job("1", user="other")))

    def test_finished_state_is_reported_once(self):
        t = SlurmJobTracker()
        t.observe("a", queue(job("1")))
        assert not t.observe("a", queue(job("1", "COMPLETING")))
        assert ids(t.observe("a", queue(job("1", "FAILED")))) == ([], ["1"])
        assert not t.observe("a", queue(job("1", "FAILED")))
        assert not t.observe("a", queue())

    def test_suspended_is_neither(self):
        t = SlurmJobTracker()
        t.observe("a", queue(job("1")))
        assert not t.observe("a", queue(job("1", "SUSPENDED")))
        assert not t.observe("a", queue(job("1")))

    def test_shrinking_array_of_old_squeue_has_not_ended(self):
        t = SlurmJobTracker()
        t.observe("a", queue(job("12_[1-3]", "PENDING")))
        assert not t.observe("a", queue(job("12_1"), job("12_[2-3]", "PENDING")))
        assert not t.observe("a", queue(job("12_1"), job("12_2"), job("12_3")))
        assert ids(t.observe("a", queue(job("12_3")))) == ([], ["12_1", "12_2"])

    def test_cancelled_waiting_array_has_ended(self):
        t = SlurmJobTracker()
        t.observe("a", queue(job("12_[1-3]", "PENDING"), job("120_1")))
        assert ids(t.observe("a", queue(job("120_1")))) == ([], ["12_[1-3]"])
