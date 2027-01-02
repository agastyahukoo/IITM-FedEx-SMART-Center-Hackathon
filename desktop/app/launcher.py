import argparse
import hashlib
import importlib
import io
import json
import os
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def everyday(path: Path) -> Path:
    text = str(path)
    return Path(text[4:]) if text.startswith("\\\\?\\") and text[5:6] == ":" else path


ROOT = everyday(Path(__file__).resolve().parent)
ROLES = ("MIGRATOR", "APP_API", "APP_WORKER", "APP_GATEWAY", "APP_MODELS", "APP_RETENTION")
TOKENS = ("GATEWAY_TOKEN", "INTERNAL_TOKEN", "SESSION_SECRET", "WEBHOOK_SECRET", "CONNECTION_KEY")
SERVICES = {
    "api": "tracer.api.app",
    "models": "tracer.manager.app",
    "gateway": "tracer.gateway.app",
    "worker": "tracer.worker.main",
}
SERVICE = "import sys; from {} import run; sys.stdin.readline() and run()"
# Where llama.cpp, vLLM and LM Studio listen unless they are told otherwise
MODEL_SERVERS = ["http://127.0.0.1:8080", "http://127.0.0.1:8000", "http://127.0.0.1:1234"]
OLLAMA = "ollama.exe" if sys.platform == "win32" else "ollama"
RESTARTS = 3
LOG_BYTES = 5_000_000
READY_S = 240
QUIET: dict[str, Any] = {"creationflags": 0x08000000} if sys.platform == "win32" else {}


class Failed(Exception):
    def __init__(self, text: str, detail: str = "") -> None:
        super().__init__(text)
        self.detail = detail


class Leaving(Exception):
    pass


def tell(event: str, **more: Any) -> None:
    print(json.dumps({"event": event, **more}), flush=True)


def end_children_with_us() -> None:
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    limits = (ctypes.c_ulonglong * 18)()
    limits[2] = 0x2000
    job = kernel.CreateJobObjectW(None, None)
    kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
    kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())


def plain(folder: Path) -> Path:
    if sys.platform != "win32" or str(folder).isascii():
        return folder
    import _winapi
    import ctypes

    short = ctypes.create_unicode_buffer(32768)
    if ctypes.windll.kernel32.GetShortPathNameW(str(folder), short, len(short)) and short.value.isascii():
        return Path(short.value)
    name = hashlib.sha256(str(folder).encode()).hexdigest()[:16]
    link = Path(os.environ["PROGRAMDATA"]) / f"Tracer-{name}"
    if not link.exists():
        _winapi.CreateJunction(str(folder), str(link))
    if not link.samefile(folder):
        raise Failed(f"The folder {folder} cannot hold the database.")
    return link


def free_ports(count: int) -> list[int]:
    held = [socket.socket() for _ in range(count)]
    try:
        for one in held:
            one.bind(("127.0.0.1", 0))
        return [one.getsockname()[1] for one in held]
    finally:
        for one in held:
            one.close()


def usual_port(data: Path, free: int) -> int:
    """Keep the address of the app the same, so that assistants set up to read Tracer still find it."""
    path = data / "port"
    try:
        held = int(path.read_text(encoding="ascii"))
        with socket.socket() as probe:
            if 1024 <= held <= 65535:
                probe.bind(("127.0.0.1", held))
                return held
    except (OSError, ValueError):
        pass
    path.write_text(str(free), encoding="ascii")
    return free


def keys_of(data: Path) -> dict[str, str]:
    path = data / "keys.json"
    held = dict(json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else {}
    keys = {name: secrets.token_urlsafe(32) for name in TOKENS}
    keys |= {f"PASSWORD_{role}": secrets.token_hex(24) for role in ROLES}
    if keys.keys() <= held.keys():
        return held
    keys |= held
    partial = path.with_suffix(".part")
    partial.write_text(json.dumps(keys), encoding="utf-8")
    partial.chmod(0o600)
    partial.replace(path)
    return keys


def end_of(path: Path, lines: int = 12) -> str:
    text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    return "\n".join(text.strip().splitlines()[-lines:])


def shorten(logs: Path) -> None:
    for path in logs.glob("*.log"):
        if path.stat().st_size > LOG_BYTES:
            path.replace(path.with_suffix(".old"))


class Database:
    def __init__(self, binaries: Path, data: Path, logs: Path, port: int, password: str) -> None:
        self.binaries, self.cluster, self.port, self.password = binaries, data / "database", port, password
        self.log = logs / "database.log"
        kept = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}
        self.environment = kept | {"PGPASSWORD": password}

    def tool(self, name: str, *words: str) -> int:
        with self.log.with_name(f"{name}.log").open("ab") as log:
            return subprocess.run(
                [str(self.binaries / name), *words],
                env=self.environment,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                check=False,
                **QUIET,
            ).returncode

    def said(self, name: str) -> str:
        return end_of(self.log.with_name(f"{name}.log"))

    def create(self) -> None:
        if (self.cluster / "PG_VERSION").is_file():
            return
        partial = self.cluster.with_name("database.part")
        shutil.rmtree(partial, ignore_errors=True)
        word = self.cluster.with_name("word")
        word.write_text(self.password + "\n", encoding="ascii")
        try:
            options = ("-U", "migrator", "-A", "scram-sha-256", "--encoding=UTF8", "--locale=C")
            if self.tool("initdb", "-D", str(partial), *options, f"--pwfile={word}"):
                raise Failed("The private database could not be created.", self.said("initdb"))
        finally:
            word.unlink()
        partial.rename(self.cluster)

    def start(self) -> None:
        settings = f"-p {self.port} -c listen_addresses=127.0.0.1 -c unix_socket_directories="
        self.stop()
        if self.tool(
            "pg_ctl", "-D", str(self.cluster), "-w", "-t", "60", "-l", str(self.log), "-o", settings, "start"
        ):
            raise Failed("The private database did not start.", self.said("pg_ctl") + "\n" + end_of(self.log))

    def stop(self) -> None:
        if (self.cluster / "postmaster.pid").is_file():
            self.tool("pg_ctl", "-D", str(self.cluster), "-w", "-m", "fast", "stop")

    def url(self, role: str, password: str, name: str = "tracer") -> str:
        return f"postgresql+psycopg://{role}:{password}@127.0.0.1:{self.port}/{name}"


class App:
    def __init__(self, data: Path, binaries: Path, samples: Path) -> None:
        self.data, self.samples = data, samples
        self.logs = data / "logs"
        for folder in ("logs", "evidence", "snapshots", "runs", "live"):
            (data / folder).mkdir(parents=True, exist_ok=True)
        shorten(self.logs)
        self.keys = keys_of(data)
        self.setup_token = secrets.token_urlsafe(32)
        database, free, gateway, models = free_ports(4)
        self.api = usual_port(data, free)
        self.database = Database(
            plain(binaries), plain(data), plain(self.logs), database, self.keys["PASSWORD_MIGRATOR"]
        )
        self.address = f"http://127.0.0.1:{self.api}"
        self.environment = self.settings(gateway, models)
        self.running: dict[str, subprocess.Popen[bytes]] = {}
        self.restarts = dict.fromkeys(SERVICES, 0)
        self.leaving = threading.Event()

    def settings(self, gateway: int, models: int) -> dict[str, str]:
        kept = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PG", "TRACER_", "PYTHON"))}
        urls = {
            f"TRACER_DB__{name}_URL": self.database.url(role, self.keys[f"PASSWORD_{role.upper()}"])
            for name, role in (
                ("API", "app_api"),
                ("WORKER", "app_worker"),
                ("GATEWAY", "app_gateway"),
                ("MODELS", "app_models"),
                ("MIGRATOR", "migrator"),
            )
        }
        ollama = os.environ.get("TRACER_MODEL__URL", "http://127.0.0.1:11434")
        return (
            kept
            | urls
            | {f"TRACER_{name}": self.keys[name] for name in TOKENS}
            | {f"TRACER_PASSWORD_{role}": self.keys[f"PASSWORD_{role}"] for role in ROLES}
            | {
                "PYTHONUTF8": "1",
                "PYTHONUNBUFFERED": "1",
                "TRACER_LOAD_IN_BACKGROUND": "true",
                "TRACER_CONFIG": str(ROOT / "config/tracer.toml"),
                "TRACER_SETUP_TOKEN": self.setup_token,
                "TRACER_AUTH__PORT": str(self.api),
                "TRACER_AUTH__PUBLIC_URL": self.address,
                "TRACER_AUTH__IDLE_MINUTES": "240",
                "TRACER_GATEWAY__PORT": str(gateway),
                "TRACER_GATEWAY__URL": f"http://127.0.0.1:{gateway}",
                "TRACER_MANAGER__PORT": str(models),
                "TRACER_MANAGER__URL": f"http://127.0.0.1:{models}",
                "TRACER_MANAGER__OLLAMA_URL": ollama,
                "TRACER_MANAGER__CATALOG_PATH": str(ROOT / "config/model_catalog.toml"),
                "TRACER_MANAGER__MODEL_DIR": str(Path.home() / ".ollama"),
                "TRACER_MANAGER__START_OLLAMA": "true",
                "TRACER_MANAGER__OLLAMA_PROGRAM": str(ROOT.parent / "ollama" / OLLAMA),
                "TRACER_MANAGER__AGENTS": "true",
                "TRACER_ONLINE__AVAILABLE": "true",
                "TRACER_SERVERS__ADDRESSES": json.dumps(MODEL_SERVERS),
                "TRACER_SERVERS__CUSTOM": "true",
                "TRACER_MODEL__URL": ollama,
                "TRACER_MODEL__ENABLED": "true",
                "TRACER_MODEL__DIGEST": "",
                "TRACER_BUNDLES__ROOT": str(self.data / "evidence"),
                "TRACER_BUNDLES__IMPORTS": str(self.samples),
                "TRACER_BUNDLES__MAPPINGS_DIR": str(ROOT / "config/source_mappings"),
                "TRACER_LIVE__ROOT": str(self.data / "live"),
                "TRACER_LIVE__SNAPSHOTS": str(self.data / "snapshots"),
                "TRACER_MONITOR__INTERVAL_S": "5",
                "TRACER_RUNS_DIR": str(self.data / "runs"),
                "TRACER_UI_DIR": str(ROOT / "ui"),
                "TRACER_PLAYBOOKS_DIR": str(ROOT / "playbooks"),
                "TRACER_PROMPTS_DIR": str(ROOT / "prompts"),
            }
        )

    def python(self, *words: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, *words],
            cwd=ROOT,
            env=self.environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            **QUIET,
        )

    def prepare(self) -> None:
        imports = threading.Thread(target=load_migrations, daemon=True)
        if not (self.database.cluster / "PG_VERSION").is_file():
            tell("status", text="Creating the private database")
            imports.start()
            self.database.create()
        self.database.start()
        address = self.database.url("migrator", self.keys["PASSWORD_MIGRATOR"])
        try:
            upgrade(address, {k: v for k, v in self.environment.items() if k.startswith("TRACER_PASSWORD_")})
        except Exception as error:
            raise Failed("The database could not be brought up to date.", str(error)[:2000]) from error

    def load(self, name: str) -> None:
        with (self.logs / f"{name}.log").open("ab") as log:
            self.running[name] = subprocess.Popen(
                [sys.executable, "-c", SERVICE.format(SERVICES[name])],
                cwd=ROOT,
                env=self.environment,
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=log,
                **QUIET,
            )

    def go(self, name: str) -> None:
        pipe = self.running[name].stdin
        try:
            if pipe:
                pipe.write(b"go\n")
                pipe.flush()
        except OSError:
            return

    def launch(self, name: str) -> None:
        self.load(name)
        self.go(name)

    def answers(self, address: str) -> bool:
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(address, timeout=3) as response:
                return bool(response.status == 200)
        except (urllib.error.URLError, OSError):
            return False

    def wait_for(self, address: str) -> None:
        deadline = time.monotonic() + READY_S
        while not self.answers(address):
            self.watch()
            if self.leaving.wait(0.1):
                raise Leaving
            if time.monotonic() > deadline:
                raise Failed("Tracer did not start in time.", end_of(self.logs / "api.log"))

    def start(self) -> None:
        self.load("api")
        self.prepare()
        tell("status", text="Opening Tracer")
        self.go("api")
        self.launch("models")
        self.wait_for(f"{self.address}/api/v1/healthz")
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            f"{self.address}/api/v1/setup/status", timeout=10
        ) as response:
            first = bool(json.load(response).get("needs_account"))
        tell("ready", url=f"{self.address}/" + (f"#/start/{self.setup_token}" if first else ""))
        self.launch("gateway")
        self.demo(None)
        self.wait_for(f"{self.environment['TRACER_GATEWAY__URL']}/healthz")
        self.launch("worker")

    def rehearse(self) -> None:
        self.prepare()
        self.demo(None)
        for name in SERVICES:
            self.load(name)
        for name in ("api", "models", "gateway"):
            self.go(name)
        self.wait_for(f"{self.address}/api/v1/healthz")
        self.wait_for(f"{self.environment['TRACER_GATEWAY__URL']}/healthz")

    def watch(self) -> None:
        for name, process in list(self.running.items()):
            if process.poll() is None:
                continue
            self.restarts[name] += 1
            if self.restarts[name] > RESTARTS and name == "models":
                del self.running[name]
                tell(
                    "problem", text="Local AI models are not available. Tracer goes on with its fixed rules."
                )
                continue
            if self.restarts[name] > RESTARTS:
                raise Failed(f"Part of Tracer ({name}) keeps stopping.", end_of(self.logs / f"{name}.log"))
            self.launch(name)

    def demo(self, fault: str | None) -> str:
        try:
            from testplatform.lab import __main__ as lab
        except ImportError:
            return "This build has no demo platform."
        lab.TRUTH = self.data / "demo-truth.json"
        truth = lab.make(self.data / "live", fault)
        if fault is None:
            return "The demo parcel hub runs normally again."
        return f"Demo: {truth['what']} ({truth['component']}). Tracer should notice within a minute."

    def bring_in(self, source: Path) -> str:
        label = re.sub(r"[^a-z0-9]+", "_", source.name.lower()).strip("_") or "evidence"
        target = self.data / "evidence" / f"{label}_{time.strftime('%Y%m%d_%H%M%S')}"
        partial = self.data / "runs" / target.name
        done = self.python("-m", "tracer.ingest", str(source), str(partial))
        if done.returncode:
            shutil.rmtree(partial, ignore_errors=True)
            lines = done.stderr.strip().splitlines()
            raise Failed(lines[-1] if lines else "The folder could not be read.")
        partial.rename(target)
        return (
            f"{source.name} was added. Find it under Recorded cases in a few seconds and choose Investigate."
        )

    def obey(self, line: str) -> bool:
        word, _, rest = line.strip().partition(" ")
        try:
            if word == "stop":
                return False
            if word in {"break", "repair"}:
                tell("notice", text=self.demo("surprise" if word == "break" else None))
            elif word == "import" and rest:
                tell("notice", text=self.bring_in(Path(rest)))
        except (Failed, OSError, ValueError) as error:
            tell("problem", text=str(error))
        return True

    def stop(self) -> None:
        for process in self.running.values():
            process.terminate()
        for process in self.running.values():
            try:
                process.wait(8)
            except subprocess.TimeoutExpired:
                process.kill()
        self.database.stop()


def load_migrations() -> None:
    for name in ("alembic.command", "sqlalchemy.dialects.postgresql.psycopg", "tracer.db.schema"):
        importlib.import_module(name)


def upgrade(address: str, passwords: dict[str, str]) -> None:
    import psycopg

    from tracer.db.schema import REVISION

    plain_address = address.replace("+psycopg", "")
    server = plain_address.rpartition("/")[0]
    with psycopg.connect(f"{server}/postgres", autocommit=True) as connection:
        if not connection.execute("select 1 from pg_database where datname = 'tracer'").fetchone():
            connection.execute("create database tracer")
    with psycopg.connect(plain_address) as connection:
        made = connection.execute("select to_regclass('alembic_version')").fetchone() != (None,)
        if made and connection.execute("select version_num from alembic_version").fetchone() == (REVISION,):
            return
    from alembic.config import Config

    from alembic import command

    os.environ |= passwords | {"TRACER_MIGRATE_URL": address}
    config = Config()
    config.set_main_option("script_location", str(ROOT / "alembic").replace("%", "%%"))
    command.upgrade(config, "head")


def listen(lines: "queue.Queue[str]", leaving: threading.Event) -> None:
    for line in sys.stdin:
        lines.put(line)
    leaving.set()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Runs a private database and Tracer's own services for one person on one computer. The window starts it, reads one JSON event a line from it and sends it one command a line. It stops when its input closes."
    )
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--postgres", type=Path, default=ROOT.parent / "pgsql/bin")
    parser.add_argument("--samples", type=Path, default=ROOT / "samples")
    parser.add_argument("--rehearse", action="store_true", help="prepare the first start and stop again")
    args = parser.parse_args()
    end_children_with_us()
    app = App(*(everyday(folder.resolve()) for folder in (args.data, args.postgres, args.samples)))
    lines: queue.Queue[str] = queue.Queue()
    if not args.rehearse:
        if isinstance(sys.stdin, io.TextIOWrapper):
            sys.stdin.reconfigure(encoding="utf-8")
        threading.Thread(target=listen, args=(lines, app.leaving), daemon=True).start()
    try:
        if args.rehearse:
            app.rehearse()
            return 0
        app.start()
        while not app.leaving.is_set():
            app.watch()
            try:
                if not app.obey(lines.get(timeout=0.5)):
                    break
            except queue.Empty:
                continue
        return 0
    except Leaving:
        return 0
    except Failed as error:
        tell("failed", text=str(error), detail=error.detail)
        return 1
    except OSError as error:
        tell("failed", text="Windows or the disk refused a step.", detail=str(error))
        return 1
    finally:
        app.stop()


if __name__ == "__main__":
    sys.exit(main())
