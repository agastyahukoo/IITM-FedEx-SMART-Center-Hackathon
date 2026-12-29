import os
import platform
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

GPU_QUERY = ["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"]
UNREADABLE = {"[n/a]", "[not supported]", "n/a", ""}


@dataclass
class Gpu:
    name: str
    vram_total_mb: int
    vram_free_mb: int


@dataclass
class Hardware:
    cpu_model: str
    cpu_cores: int
    architecture: str
    ram_total_gb: float
    ram_free_gb: float
    disk_path: str
    disk_total_gb: float
    disk_free_gb: float
    gpu_status: str
    gpu_note: str
    gpus: list[Gpu] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    def best_gpu(self) -> Gpu | None:
        return max(self.gpus, key=lambda gpu: gpu.vram_free_mb, default=None)


def parse_meminfo(text: str) -> tuple[float, float]:
    values = {m.group(1): int(m.group(2)) for m in re.finditer(r"^(\w+):\s+(\d+) kB", text, re.M)}
    total = values.get("MemTotal", 0) / 1024 / 1024
    free = values.get("MemAvailable", values.get("MemFree", 0)) / 1024 / 1024
    return round(total, 2), round(free, 2)


def windows_memory() -> tuple[float, float]:
    if sys.platform != "win32":
        return 0.0, 0.0
    import ctypes

    status = (ctypes.c_ulonglong * 8)()
    status[0] = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return 0.0, 0.0
    return round(status[1] / 2**30, 2), round(status[2] / 2**30, 2)


def windows_processor() -> str:
    if sys.platform != "win32":
        return ""
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
        ) as key:
            return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
    except OSError:
        return ""


def parse_cpuinfo(text: str) -> tuple[str, int]:
    names = re.findall(r"^(?:model name|Model|Hardware)\s*:\s*(.+)$", text, re.M)
    cores = len(re.findall(r"^processor\s*:", text, re.M))
    return (names[0].strip() if names else ""), cores


def parse_gpu_csv(output: str) -> list[Gpu]:
    gpus = []
    for line in output.strip().splitlines():
        parts = [part.strip() for part in line.rsplit(",", 2)]
        if len(parts) != 3 or any(part.lower() in UNREADABLE for part in parts):
            continue
        try:
            gpus.append(Gpu(parts[0], int(float(parts[1])), int(float(parts[2]))))
        except ValueError:
            continue
    return gpus


@dataclass
class Completed:
    returncode: int
    stdout: str
    stderr: str


Runner = Callable[[list[str]], Completed]
Disk = Callable[[Path], Any]


def run_command(argv: list[str]) -> Completed:
    result = subprocess.run(argv, capture_output=True, text=True, timeout=8, check=False)
    return Completed(result.returncode, result.stdout, result.stderr)


def read_gpus(runner: Runner, machine: str, system: str) -> tuple[str, str, list[Gpu]]:
    try:
        result = runner(GPU_QUERY)
    except OSError:
        result = None
    except subprocess.TimeoutExpired:
        return "unreadable", "The GPU driver did not answer in time, so the GPU was not used.", []
    if result is not None and result.returncode == 0:
        gpus = parse_gpu_csv(result.stdout)
        if gpus:
            return "nvidia", f"{len(gpus)} NVIDIA GPU{'s' if len(gpus) > 1 else ''} found.", gpus
        return "none", "The NVIDIA tool found no GPU. Models will run on the CPU.", []
    if result is not None and "driver" in (result.stdout + result.stderr).lower():
        return (
            "driver_unavailable",
            "An NVIDIA GPU may be present, but its driver is not reachable from this container.",
            [],
        )
    if system == "Darwin" and machine == "arm64":
        return (
            "apple_silicon",
            "Apple Silicon detected. Docker cannot use the Apple GPU, so models run on the CPU.",
            [],
        )
    if machine in {"aarch64", "arm64"}:
        return (
            "arm_no_gpu",
            "An ARM processor without an NVIDIA GPU. On Apple Silicon, Docker cannot use the GPU, so models run on the CPU.",
            [],
        )
    return "none", "No NVIDIA GPU was found. Models will run on the CPU.", []


def read_text(path: str) -> str:
    try:
        return Path(path).read_text()
    except OSError:
        return ""


def probe(
    model_dir: Path,
    runner: Runner = run_command,
    cpuinfo: str | None = None,
    meminfo: str | None = None,
    disk: Disk = shutil.disk_usage,
) -> Hardware:
    machine, system = platform.machine().lower(), platform.system()
    cpu_name, cpu_threads = parse_cpuinfo(read_text("/proc/cpuinfo") if cpuinfo is None else cpuinfo)
    total, free = parse_meminfo(read_text("/proc/meminfo") if meminfo is None else meminfo)
    if not total:
        total, free = windows_memory()
    target = model_dir if model_dir.exists() else Path("/")
    usage = disk(target)
    status, note, gpus = read_gpus(runner, machine, system)
    return Hardware(
        cpu_model=cpu_name or windows_processor() or platform.processor() or machine,
        cpu_cores=os.cpu_count() or cpu_threads or 1,
        architecture=machine,
        ram_total_gb=total,
        ram_free_gb=free,
        disk_path=str(target),
        disk_total_gb=round(usage.total / 1e9, 1),
        disk_free_gb=round(usage.free / 1e9, 1),
        gpu_status=status,
        gpu_note=note,
        gpus=gpus,
    )
