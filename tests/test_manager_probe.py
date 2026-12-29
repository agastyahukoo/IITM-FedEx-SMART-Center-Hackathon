import json
import subprocess
from pathlib import Path

import pytest

from tests.helpers import ROOT
from tracer.manager.probe import (
    Completed,
    Runner,
    parse_cpuinfo,
    parse_gpu_csv,
    parse_meminfo,
    probe,
    read_gpus,
)

OUTPUTS = json.loads((ROOT / "tests/data/nvidia_smi_outputs.json").read_text())
MEMINFO = "MemTotal:       32768000 kB\nMemFree:         1024000 kB\nMemAvailable:   24576000 kB\n"
CPUINFO = (
    "processor\t: 0\nmodel name\t: AMD Ryzen 7 7840HS\nprocessor\t: 1\nmodel name\t: AMD Ryzen 7 7840HS\n"
)


def runner_for(output: str, code: int = 0) -> Runner:
    return lambda argv: Completed(code, output, "")


def test_single_gpu_is_parsed() -> None:
    gpus = parse_gpu_csv(OUTPUTS["single_rtx"])
    assert [(g.name, g.vram_total_mb, g.vram_free_mb) for g in gpus] == [
        ("NVIDIA GeForce RTX 4070 Laptop GPU", 8188, 7021)
    ]


def test_two_gpus_and_best_gpu_by_free_memory(tmp_path: Path) -> None:
    hardware = probe(tmp_path, runner_for(OUTPUTS["two_gpus"]), CPUINFO, MEMINFO)
    assert len(hardware.gpus) == 2 and hardware.gpu_status == "nvidia"
    assert hardware.best_gpu() is not None and hardware.best_gpu().name == "NVIDIA RTX A4000"


def test_gpu_name_containing_a_comma_is_kept() -> None:
    assert parse_gpu_csv(OUTPUTS["name_with_comma"])[0].name == "NVIDIA Tesla T4, Rev 2"


def test_unreadable_memory_fields_are_skipped() -> None:
    assert parse_gpu_csv(OUTPUTS["not_supported"]) == []


def test_no_devices_is_reported_as_no_gpu() -> None:
    status, note, gpus = read_gpus(runner_for(OUTPUTS["no_devices"]), "x86_64", "Linux")
    assert (status, gpus) == ("none", []) and "CPU" in note


def test_driver_failure_is_distinct_from_no_gpu() -> None:
    status, note, _ = read_gpus(runner_for(OUTPUTS["driver_failed"], 9), "x86_64", "Linux")
    assert status == "driver_unavailable" and "driver" in note


def test_missing_tool_means_no_gpu() -> None:
    def missing(argv: list[str]) -> Completed:
        raise FileNotFoundError

    assert read_gpus(missing, "x86_64", "Linux")[0] == "none"


def test_a_tool_that_may_not_be_run_means_no_gpu() -> None:
    def denied(argv: list[str]) -> Completed:
        raise PermissionError

    assert read_gpus(denied, "AMD64", "Windows")[0] == "none"


def test_apple_silicon_and_arm_are_reported_clearly() -> None:
    def missing(argv: list[str]) -> Completed:
        raise FileNotFoundError

    apple = read_gpus(missing, "arm64", "Darwin")
    arm = read_gpus(missing, "aarch64", "Linux")
    assert apple[0] == "apple_silicon" and "Apple" in apple[1]
    assert arm[0] == "arm_no_gpu" and "CPU" in arm[1]


def test_slow_driver_is_handled() -> None:
    def slow(argv: list[str]) -> Completed:
        raise subprocess.TimeoutExpired(argv, 8)

    assert read_gpus(slow, "x86_64", "Linux")[0] == "unreadable"


def test_memory_and_cpu_parsing() -> None:
    assert parse_meminfo(MEMINFO) == (31.25, 23.44)
    assert parse_cpuinfo(CPUINFO) == ("AMD Ryzen 7 7840HS", 2)


def test_probe_reports_disk_on_the_model_volume(tmp_path: Path) -> None:
    hardware = probe(tmp_path, runner_for(OUTPUTS["empty"], 1), CPUINFO, MEMINFO)
    assert hardware.disk_path == str(tmp_path) and hardware.disk_free_gb > 0
    assert hardware.cpu_model == "AMD Ryzen 7 7840HS" and hardware.ram_free_gb == 23.44


@pytest.mark.parametrize("key", ["empty", "no_devices", "driver_failed"])
def test_unusable_outputs_never_produce_gpus(key: str) -> None:
    assert parse_gpu_csv(OUTPUTS[key]) == []
