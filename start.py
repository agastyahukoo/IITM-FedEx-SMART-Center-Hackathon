"""Run the parcel lab on a private, temporary PostgreSQL cluster."""

import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def pg_bin() -> Path:
    candidates = []
    if os.getenv("PG_BIN"):
        candidates.append(Path(os.environ["PG_BIN"]))
    if ctl := shutil.which("pg_ctl"):
        candidates.append(Path(ctl).parent)
    for base in (
        Path(os.getenv("PROGRAMFILES", "C:/Program Files")) / "PostgreSQL",
        Path("/Library/PostgreSQL"),
        Path("/usr/lib/postgresql"),
        Path("/Applications/Postgres.app/Contents/Versions"),
    ):
        candidates.extend(sorted(base.glob("*/bin"), reverse=True))
    for prefix in ("/opt/homebrew/opt", "/usr/local/opt"):
        candidates.extend(sorted(Path(prefix).glob("postgresql*/bin"), reverse=True))
    for folder in candidates:
        if all(shutil.which(name, path=str(folder)) for name in ("initdb", "pg_ctl", "postgres")):
            return folder.resolve()
    raise SystemExit("Install PostgreSQL 16 or 17 and set PG_BIN to its bin directory.")


def database_env(port: int) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PG", "TRACER_"))}
    for role in ("MIGRATOR", "APP_API", "APP_WORKER", "APP_GATEWAY", "APP_MODELS"):
        env["TRACER_PASSWORD_" + role] = secrets.token_hex(24)
    env.update(PGPORT=str(port), PGHOSTADDR="127.0.0.1", PYTHONUTF8="1", PYTHONUNBUFFERED="1")
    for key in ("URL", "NAME", "DIGEST", "PROFILE", "SEED", "TEMPERATURE", "NUM_CTX", "STARTUP_WAIT_S"):
        name = "TRACER_MODEL__" + key
        if name in os.environ:
            env[name] = os.environ[name]
    env.setdefault("TRACER_MODEL__URL", "http://127.0.0.1:11434")
    return env


def launch(pg: Path, folder: Path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = database_env(port)
    data = folder / "data"
    pw = folder / "password"
    pw.write_text(env["TRACER_PASSWORD_MIGRATOR"] + "\n", encoding="ascii")
    subprocess.run(
        [
            str(pg / "initdb"),
            "-D",
            str(data),
            "-U",
            "migrator",
            "-A",
            "scram-sha-256",
            "--encoding=UTF8",
            "--locale=C",
            f"--pwfile={pw}",
        ],
        env=env,
        check=True,
    )
    pw.unlink()
    with (data / "postgresql.conf").open("a", encoding="utf-8") as settings:
        settings.write(f"\nlisten_addresses = '127.0.0.1'\nport = {port}\nunix_socket_directories = ''\n")
    ctl = [str(pg / "pg_ctl"), "-D", str(data), "-w"]
    log = folder / "postgres.log"
    try:
        subprocess.run([*ctl, "-l", str(log), "start"], env=env, check=True)
        bundle = sys.argv[1:2] == ["--bundle"]
        module = "eval.run_local" if bundle else "eval.lab_live"
        args = sys.argv[2:] if bundle else sys.argv[1:]
        subprocess.run([sys.executable, "-m", module, *args], cwd=ROOT, env=env, check=True)
    except subprocess.CalledProcessError:
        if log.exists():
            print(log.read_text(errors="replace")[-1500:], file=sys.stderr)
        raise
    finally:
        if (data / "postmaster.pid").exists():
            subprocess.run([*ctl, "-m", "fast", "stop"], env=env, check=True)


def main() -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        raise SystemExit("Run as a normal user. PostgreSQL cannot start as root.")
    pg = pg_bin()
    if sys.argv[1:2] != ["--bundle"]:
        npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        if not npm:
            raise SystemExit("Install Node.js 22 with npm.")
        ui = ROOT / "ui"
        if not (ui / "node_modules" / "vite" / "package.json").is_file():
            subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=ui, check=True)
        subprocess.run([npm, "run", "build"], cwd=ui, check=True)
    with tempfile.TemporaryDirectory(prefix="tracer-") as folder:
        launch(pg, Path(folder))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
