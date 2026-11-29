"""nvidia-smi output parser tests — port of NvidiaSMIParserTests.swift (shared fixtures)."""
import pytest

from gtop.models import IdleThreshold
from gtop.nvidia_smi import NvidiaSMIParseError, NvidiaSMIParser


class TestFullOutputParsing:
    def test_multi_gpu_na_fields_processes_and_ps(self, load_fixture):
        parser = NvidiaSMIParser()
        result = parser.parse(load_fixture("nvidia_smi_full.txt"))

        assert result.remote_hostname == "gpu-box-01"
        assert len(result.gpus) == 2

        gpu0 = result.gpus[0]
        assert gpu0.index == 0
        assert gpu0.short_name == "H100 80GB HBM3"
        assert gpu0.gpu_utilization == 92
        assert gpu0.memory_used_mib == 65536
        assert gpu0.fan_speed_percent is None
        assert gpu0.pstate == "P0"
        assert len(gpu0.processes) == 2

        p0 = gpu0.processes[0]
        assert p0.pid == 12345
        assert p0.user == "alice"
        assert p0.elapsed_time == "2-03:14:05"
        assert p0.command_line == "python3 train.py --lr 1e-4"
        assert p0.used_memory_mib == 64800

        p1 = gpu0.processes[1]
        assert p1.pid == 99999
        # Commas inside process_name are re-joined
        assert p1.process_name == "/weird, path/worker"
        assert p1.used_memory_mib is None
        assert p1.user == "unknown"

        gpu1 = result.gpus[1]
        assert gpu1.short_name == "RTX 4090"
        assert gpu1.fan_speed_percent == 30
        assert len(gpu1.processes) == 1
        assert gpu1.processes[0].type.value == "Graphics"
        standard = IdleThreshold(max_gpu_utilization=10, max_memory_percent=10, max_memory_mib=1024, require_no_processes=False)
        strict = IdleThreshold(max_gpu_utilization=10, max_memory_percent=10, max_memory_mib=1024, require_no_processes=True)
        assert gpu1.is_idle(standard)
        assert not gpu1.is_idle(strict)


class TestErrorDetection:
    def test_no_nvidia_smi(self, load_fixture):
        parser = NvidiaSMIParser()
        with pytest.raises(NvidiaSMIParseError) as excinfo:
            parser.parse(load_fixture("nvidia_smi_no_smi.txt"))
        assert excinfo.value.kind == NvidiaSMIParseError.NO_NVIDIA_SMI

    def test_driver_communication_failure(self, load_fixture):
        parser = NvidiaSMIParser()
        with pytest.raises(NvidiaSMIParseError) as excinfo:
            parser.parse(load_fixture("nvidia_smi_driver_fail.txt"))
        assert excinfo.value.kind == NvidiaSMIParseError.SMI_COMMAND_FAILED
        assert "NVIDIA-SMI has failed" in excinfo.value.detail
