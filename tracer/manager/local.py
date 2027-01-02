import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

INSTALL_PAGES = {
    "win32": "https://ollama.com/download/windows",
    "darwin": "https://ollama.com/download/mac",
}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class Started(Protocol):
    def poll(self) -> int | None: ...
    def terminate(self) -> None: ...


Launch = Callable[[list[str], dict[str, str]], Started]


def launch_quietly(command: list[str], environment: dict[str, str]) -> Started:
    quiet: dict[str, Any] = {}
    if sys.platform == "win32":
        quiet["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.Popen(
        command,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **quiet,
    )


def places(environment: Mapping[str, str]) -> list[Path]:
    found = []
    if local := environment.get("LOCALAPPDATA"):
        found.append(Path(local) / "Programs/Ollama/ollama.exe")
    if programs := environment.get("PROGRAMFILES"):
        found.append(Path(programs) / "Ollama/ollama.exe")
    if sys.platform == "darwin":
        found.append(Path("/Applications/Ollama.app/Contents/Resources/ollama"))
    return found


class LocalOllama:
    """An Ollama the person installed, or else the one that comes with the desktop app."""

    def __init__(
        self,
        url: str,
        managed: bool,
        environment: Mapping[str, str] | None = None,
        launch: Launch = launch_quietly,
        which: Callable[[str], str | None] = shutil.which,
        own: Path | None = None,
    ) -> None:
        self.url = url
        self.environment = dict(os.environ if environment is None else environment)
        self.launch = launch
        self.which = which
        self.own = own
        self.managed = managed and urlsplit(url).hostname in LOOPBACK
        self.running: Started | None = None

    def program(self) -> Path | None:
        if not self.managed:
            return None
        known = next((path for path in places(self.environment) if path.is_file()), None)
        if known is None and (listed := self.which("ollama")):
            known = Path(listed)
        if known is None and self.own is not None and self.own.is_file():
            known = self.own
        return known

    def state(self, reachable: bool) -> str:
        if reachable:
            return "running"
        if not self.managed:
            return "stopped"
        if self.program() is None:
            return "missing"
        return "starting" if self.running is not None and self.running.poll() is None else "stopped"

    def start(self) -> bool:
        program = self.program()
        if program is None:
            return False
        if self.running is None or self.running.poll() is not None:
            environment = {
                k: v for k, v in self.environment.items() if not k.startswith(("TRACER_", "PYTHON"))
            }
            address = urlsplit(self.url)
            environment["OLLAMA_HOST"] = f"{address.hostname}:{address.port or 11434}"
            if program == self.own:
                # The app carries the Vulkan parts, which reach NVIDIA, AMD and Intel cards alike.
                environment.setdefault("OLLAMA_VULKAN", "1")
            self.running = self.launch([str(program), "serve"], environment)
        return True

    def stop(self) -> None:
        """End only what this service started itself."""
        if self.running is not None and self.running.poll() is None:
            self.running.terminate()

    def install_page(self) -> str:
        return INSTALL_PAGES.get(sys.platform, "https://ollama.com/download")
