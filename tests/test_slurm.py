"""Slurm parsing tests — port of SlurmParserTests.swift (shared fixtures)."""
from gtop.nvidia_smi import NvidiaSMIParser
from gtop.slurm import SlurmNodeStateCategory, SlurmJobState, expand_node_list


class TestFullSlurmClusterParsing:
    def test_login_node_scontrol_tres_v2_jobs(self, load_fixture):
        parser = NvidiaSMIParser()
        result = parser.parse(load_fixture("slurm_login_full.txt"))

        assert result.remote_hostname == "login01.hpc.edu"
        assert result.remote_username == "cliecy"
        assert not result.gpus

        slurm = result.slurm
        assert slurm is not None
        assert slurm.current_user == "cliecy"
        assert len(slurm.nodes) == 3
        assert slurm.total_gpus == 24
        assert slurm.allocated_gpus == 4
        # gpu-01: 4 free, gpu-02: 8 free, gpu-03 DRAIN: 0 => 12 total free
        assert slurm.free_gpus == 12

        node1 = next(n for n in slurm.nodes if n.name == "gpu-01")
        assert node1.gpu_type == "H100"
        assert node1.allocated_gpus == 4
        assert node1.free_gpus == 4
        assert node1.state_category is SlurmNodeStateCategory.mixed
        assert node1.suggested_srun_command() == "srun -p gpu -w gpu-01 --gres=gpu:1 --pty bash"

        node3 = next(n for n in slurm.nodes if n.name == "gpu-03")
        assert node3.state_category is SlurmNodeStateCategory.draining
        assert node3.free_gpus == 0
        assert node3.reason == "ECC GPU error [root@2026-11-22]"

        assert len(slurm.jobs) == 2
        my_job = slurm.jobs[0]
        assert my_job.job_id == "10023"
        assert my_job.is_owned_by("cliecy")
        assert my_job.gpu_count == 4
        assert my_job.gpu_type == "H100"
        # Pipes inside the job Name must survive (maxsplit parsing)
        assert my_job.name == "train|pipe|name"

        pending_job = slurm.jobs[1]
        assert pending_job.state is SlurmJobState.pending
        assert pending_job.gpu_count == 16  # 8 per node * 2 nodes
        assert pending_job.reason == "(Resources)"

        gpu_part = next(p for p in slurm.partitions if p.name == "gpu")
        assert gpu_part.is_default
        assert gpu_part.total_gpus == 16
        assert gpu_part.free_gpus == 12


class TestNodeListExpansion:
    def test_ranges_with_zero_padding(self):
        assert expand_node_list("gpu-[01-03,05],h100-09") == [
            "gpu-01", "gpu-02", "gpu-03", "gpu-05", "h100-09",
        ]

    def test_nested_brackets(self):
        assert expand_node_list("node[1-2]-gpu[01-02]") == [
            "node1-gpu01", "node1-gpu02", "node2-gpu01", "node2-gpu02",
        ]

    def test_invalid_inputs(self):
        assert expand_node_list("(Resources)") == []
        assert expand_node_list("") == []


class TestSinfoV1Fallback:
    def test_fallback_parse_and_job_inference(self, load_fixture):
        parser = NvidiaSMIParser()
        result = parser.parse(load_fixture("slurm_sinfo_v1_fallback.txt"))
        slurm = result.slurm
        assert slurm is not None
        assert len(slurm.nodes) == 2
        assert slurm.total_gpus == 8
        assert slurm.allocated_gpus == 2
        assert slurm.free_gpus == 6
        assert len(slurm.my_jobs) == 1


class TestScontrolWithoutGresTres:
    """Slurm 26.05-style clusters whose scontrol output tracks GPUs only via
    `Gres=` (no gres in CfgTRES/AllocTRES/GresUsed): allocation must be
    inferred from running jobs (shape observed on a real Gres-only cluster)."""

    def test_alloc_inferred_from_jobs_when_tres_lacks_gres(self, load_fixture):
        parser = NvidiaSMIParser()
        result = parser.parse(load_fixture("slurm_scontrol_no_gres_tres.txt"))
        slurm = result.slurm
        assert slurm is not None

        node01 = next(n for n in slurm.nodes if n.name == "hpc-node01")
        assert node01.total_gpus == 2
        assert node01.allocated_gpus == 2   # inferred from job 64481 (2x gpu on 1 node)
        assert node01.free_gpus == 0

        node05 = next(n for n in slurm.nodes if n.name == "hpc-node05")
        assert node05.total_gpus == 8
        assert node05.state_category.value == "draining"
        assert node05.allocated_gpus == 8   # inferred from job 64172
        assert node05.free_gpus == 0         # DRAIN -> not schedulable

        assert slurm.total_gpus == 10
        assert slurm.allocated_gpus == 10
        assert slurm.free_gpus == 0
