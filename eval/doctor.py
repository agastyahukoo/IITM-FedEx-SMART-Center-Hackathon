import re
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from tracer.api.deps import DEFAULT_PASSWORD, is_loopback

ROOT = Path(__file__).resolve().parent.parent
NEEDED_DISK_GB = 15


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str
    fix: str = ""
    required: bool = True


def output(*command: str) -> str | None:
    if shutil.which(command[0]) is None:
        return None
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def version_of(text: str | None) -> tuple[int, ...]:
    match = re.search(r"(\d+)\.(\d+)", text or "")
    return (int(match[1]), int(match[2])) if match else (0, 0)


def port_free(port: int) -> bool:
    with socket.socket() as sock:
        return sock.connect_ex(("127.0.0.1", port)) != 0


def read_env(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    pairs = (
        line.split("=", 1)
        for line in path.read_text().splitlines()
        if "=" in line and not line.startswith("#")
    )
    return {key.strip(): value.strip() for key, value in pairs}


def env_checks(env: dict[str, str], present: bool) -> list[Check]:
    bind = env.get("BIND", "127.0.0.1")
    defaults = [
        key
        for key in ("DEMO_REVIEWER", "ADMIN_ACCOUNT")
        if env.get(key, f"x:{DEFAULT_PASSWORD}").endswith(f":{DEFAULT_PASSWORD}")
    ]
    checks = [
        Check(
            ".env file",
            present,
            "present" if present else "not found; defaults apply",
            "cp .env.example .env",
            required=False,
        )
    ]
    if defaults and not is_loopback(bind):
        checks.append(
            Check(
                "Passwords for a network bind",
                False,
                f"BIND={bind} with the default password in {', '.join(defaults)}",
                "set new passwords in .env or BIND=127.0.0.1",
            )
        )
    elif defaults:
        checks.append(
            Check(
                "Default passwords",
                True,
                f"{', '.join(defaults)} use the default; accepted only on 127.0.0.1",
                "change them before binding to a network",
                required=False,
            )
        )
    if (
        env.get("EVAL_LOCK", "true") == "true"
        and not env.get("MODEL_DIGEST")
        and env.get("MODEL_ENABLED", "true") == "true"
    ):
        checks.append(
            Check(
                "Model digest",
                False,
                "EVAL_LOCK=true but MODEL_DIGEST is empty",
                "make up (the setup step writes the digest)",
                required=False,
            )
        )
    return checks


def gb_free(path: Path) -> float:
    return shutil.disk_usage(path).free / 1e9


def checks() -> list[Check]:
    python = sys.version_info[:2]
    node = output("node", "--version")
    compose = output("docker", "compose", "version", "--short")
    daemon = output("docker", "info", "--format", "{{.ServerVersion}}")
    gpu = output("nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader")
    ollama_up = not port_free(11434)
    env_path = ROOT / ".env"
    found = [
        Check("Python 3.12+", python >= (3, 12), f"{python[0]}.{python[1]}", "install Python 3.12 or newer"),
        Check("uv", shutil.which("uv") is not None, output("uv", "--version") or "missing", "pip install uv"),
        Check("Node 20+", version_of(node) >= (20, 0), node or "missing", "install Node.js 22"),
        Check(
            "UI packages",
            (ROOT / "ui/node_modules").is_dir(),
            "installed" if (ROOT / "ui/node_modules").is_dir() else "missing",
            "make setup",
        ),
        Check(
            "Docker Compose",
            compose is not None,
            compose or "missing",
            "install Docker Desktop or the compose plugin",
        ),
        Check(
            "Docker daemon",
            daemon is not None,
            f"server {daemon}" if daemon else "not reachable",
            "start Docker",
        ),
        Check(
            f"Disk space ({NEEDED_DISK_GB} GB)",
            gb_free(ROOT) >= NEEDED_DISK_GB,
            f"{gb_free(ROOT):.0f} GB free",
            "free disk space for images and the model",
        ),
        Check(
            "Port 8080",
            port_free(8080),
            "free" if port_free(8080) else "in use (Tracer may already be running)",
            "stop whatever uses port 8080",
            required=False,
        ),
        Check(
            "NVIDIA GPU",
            gpu is not None,
            gpu or "none found; models run on the CPU",
            "make up CPU=1",
            required=False,
        ),
        Check(
            "Ollama on this machine",
            ollama_up,
            "listening on 11434" if ollama_up else "not running (Compose starts its own)",
            "",
            required=False,
        ),
    ]
    return found + env_checks(read_env(env_path), env_path.is_file())


def main() -> None:
    results = checks()
    for check in results:
        mark = "ok  " if check.ok else ("FAIL" if check.required else "note")
        line = f"{mark} {check.name}: {check.detail}"
        print(line + (f"  -> {check.fix}" if not check.ok and check.fix else ""))
    failed = [check.name for check in results if check.required and not check.ok]
    print(f"\n{len(failed)} required check(s) failed: {', '.join(failed)}" if failed else "\nReady.")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
