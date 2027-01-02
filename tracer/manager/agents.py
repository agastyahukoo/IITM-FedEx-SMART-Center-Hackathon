"""Claude Code and Codex as models: the copy a person installed and signed in to replies to Tracer's questions.

Each question starts one short process in an empty folder with every tool switched off, so the program can
only read the masked text it is given and reply. It never sees Tracer's passwords or database.
"""

import asyncio
import contextlib
import json
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tracer.model.client import (
    ModelInfo,
    ModelResult,
    ModelTimeout,
    ModelUnavailable,
    count,
    only_json,
    strict_schema,
)

PRIVATE = ("TRACER_", "PG", "PYTHON", "CLAUDECODE", "CLAUDE_CODE_")
CHECK_S = 15.0
NO_TOOLS = (
    "shell_tool",
    "unified_exec",
    "apps",
    "plugins",
    "hooks",
    "view_image",
    "browser_use",
    "computer_use",
)


@dataclass(frozen=True)
class Ran:
    code: int
    out: str
    error: str


Run = Callable[[list[str], str, Path, dict[str, str], float], Awaitable[Ran]]


async def run_program(
    command: list[str], given: str, folder: Path, environment: dict[str, str], limit_s: float
) -> Ran:
    quiet: dict[str, Any] = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
    process = await asyncio.create_subprocess_exec(
        *command,
        cwd=folder,
        env=environment,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        **quiet,
    )
    try:
        out, error = await asyncio.wait_for(process.communicate(given.encode()), limit_s)
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    return Ran(process.returncode or 0, out.decode(errors="replace"), error.decode(errors="replace"))


@dataclass(frozen=True)
class AgentKind:
    provider: str
    label: str
    company: str
    program: str
    host: str
    models: tuple[tuple[str, str], ...]
    sign_in: str
    install_page: str
    status: tuple[str, ...]


AGENTS = {
    "claude_code": AgentKind(
        "claude_code",
        "Claude Code",
        "Anthropic",
        "claude",
        "api.anthropic.com",
        (("sonnet", "Claude Sonnet"), ("opus", "Claude Opus"), ("haiku", "Claude Haiku")),
        "claude auth login",
        "https://claude.com/product/claude-code",
        ("auth", "status"),
    ),
    "codex": AgentKind(
        "codex",
        "Codex",
        "OpenAI",
        "codex",
        "chatgpt.com",
        (("default", "The model chosen in Codex"),),
        "codex login",
        "https://openai.com/codex/",
        ("login", "status"),
    ),
}


def places(program: str, environment: Mapping[str, str]) -> list[Path]:
    """Where installers put the program. An app opened from the Dock or Start menu does not get the shell's PATH."""
    home = Path(environment.get("HOME") or environment.get("USERPROFILE") or Path.home())
    if sys.platform == "win32":
        roaming = Path(environment.get("APPDATA") or home / "AppData/Roaming")
        return [home / f".local/bin/{program}.exe", roaming / f"npm/{program}.cmd"]
    folders = (
        home / ".local/bin",
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        home / ".npm-global/bin",
    )
    return [folder / program for folder in folders]


class Agent:
    """One installed command-line assistant."""

    def __init__(
        self,
        kind: AgentKind,
        environment: Mapping[str, str] | None = None,
        run: Run = run_program,
        which: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self.kind = kind
        self.environment = dict(os.environ if environment is None else environment)
        self.run = run
        self.which = which

    def program(self) -> str | None:
        if found := self.which(self.kind.program):
            return found
        known = (p for p in places(self.kind.program, self.environment) if p.is_file())
        return next((str(p) for p in known), None)

    def clean(self, program: str) -> dict[str, str]:
        """The person's own environment without anything that belongs to Tracer."""
        kept = {k: v for k, v in self.environment.items() if not k.upper().startswith(PRIVATE)}
        kept["PATH"] = os.pathsep.join(filter(None, (str(Path(program).parent), kept.get("PATH", ""))))
        return kept

    async def ask(self, arguments: list[str], given: str, limit_s: float, folder: Path) -> Ran:
        program = self.program()
        if program is None:
            raise ModelUnavailable(f"{self.kind.label} is not installed on this computer.")
        try:
            return await self.run([program, *arguments], given, folder, self.clean(program), limit_s)
        except TimeoutError as error:
            raise ModelTimeout(f"no answer within {limit_s:.0f} s") from error
        except OSError as error:
            raise ModelUnavailable(f"{self.kind.label} could not be started.") from error

    async def state(self) -> dict[str, Any]:
        """Installed, signed in and which version, without sending anything to a model."""
        held: dict[str, Any] = {
            "provider": self.kind.provider,
            "label": self.kind.label,
            "installed": self.program() is not None,
            "signed_in": False,
            "version": None,
            "sign_in_command": self.kind.sign_in,
            "install_page": self.kind.install_page,
        }
        if not held["installed"]:
            return held
        with tempfile.TemporaryDirectory(prefix="tracer-") as folder, contextlib.suppress(ModelUnavailable):
            version, status = await asyncio.gather(
                self.ask(["--version"], "", CHECK_S, Path(folder)),
                self.ask(list(self.kind.status), "", CHECK_S, Path(folder)),
            )
            words = version.out.strip().splitlines()[-1].split() if version.out.strip() else []
            held["version"] = next((w for w in words if w[:1].isdigit()), None)
            held["signed_in"] = status.code == 0
        return held

    async def complete(
        self,
        name: str,
        system: str,
        user: str,
        schema: dict[str, Any],
        timeout_s: float,
    ) -> ModelResult:
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="tracer-") as held:
            folder = Path(held)
            answer = self.claude if self.kind.provider == "claude_code" else self.codex
            result = await answer(name, system, user, strict_schema(schema), timeout_s, folder)
        result.seconds = time.monotonic() - started
        return result

    async def claude(
        self, name: str, system: str, user: str, schema: dict[str, Any], timeout_s: float, folder: Path
    ) -> ModelResult:
        command = ["-p", "--output-format", "json", "--json-schema", json.dumps(schema)]
        command += ["--tools", "", "--system-prompt", system, "--model", name, "--effort", "low"]
        command += [
            "--safe-mode",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--disable-slash-commands",
        ]
        ran = await self.ask(command, user, timeout_s, folder)
        try:
            told = json.loads(ran.out)
        except ValueError:
            told = None
        if not isinstance(told, dict) or told.get("is_error") or ran.code:
            said = (
                str((told or {}).get("result") or ran.error).strip() if isinstance(told, dict | None) else ""
            )
            raise self.refused(said)
        structured = told.get("structured_output")
        usage = told.get("usage") or {}
        thinking = (usage.get("output_tokens_details") or {}).get("thinking_tokens")
        taken = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        return ModelResult(
            text=json.dumps(structured) if structured else only_json(str(told.get("result") or "")),
            input_tokens=sum(count(usage.get(k)) or 0 for k in taken),
            output_tokens=count(usage.get("output_tokens")),
            seconds=0.0,
            thinking_tokens=count(thinking) or 0,
        )

    async def codex(
        self, name: str, system: str, user: str, schema: dict[str, Any], timeout_s: float, folder: Path
    ) -> ModelResult:
        shape, answer = folder / "schema.json", folder / "answer.json"
        shape.write_text(json.dumps(schema))
        command = ["exec", "-", "--json", "--output-schema", str(shape), "-o", str(answer)]
        command += ["--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral"]
        command += ["--ignore-user-config", "--ignore-rules", "-c", 'web_search="disabled"']
        for feature in NO_TOOLS:
            command += ["-c", f"features.{feature}=false"]
        if name != "default":
            command += ["--model", name]
        ran = await self.ask(command, f"{system}\n\n{user}", timeout_s, folder)
        if ran.code or not answer.is_file():
            raise self.refused(ran.error)
        usage: dict[str, Any] = {}
        for line in ran.out.splitlines():
            with contextlib.suppress(ValueError):
                event = json.loads(line)
                if isinstance(event, dict) and event.get("type") == "turn.completed":
                    usage = event.get("usage") or {}
        return ModelResult(
            text=only_json(answer.read_text()),
            input_tokens=count(usage.get("input_tokens")),
            output_tokens=count(usage.get("output_tokens")),
            seconds=0.0,
            thinking_tokens=count(usage.get("reasoning_output_tokens")) or 0,
        )

    def refused(self, said: str) -> ModelUnavailable:
        low = said.lower()
        if "log in" in low or "login" in low or "logged in" in low or "authenticat" in low:
            return ModelUnavailable(
                f"{self.kind.label} is not signed in. Run `{self.kind.sign_in}` in a terminal."
            )
        if "limit" in low:
            return ModelUnavailable(f"{self.kind.label} has reached the usage limit of its account.")
        return ModelUnavailable(f"{self.kind.label} did not answer.")


class AgentClient:
    """An agent seen as any other model."""

    def __init__(self, agent: Agent, name: str) -> None:
        self.agent = agent
        self.name = name

    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult:
        return await self.agent.complete(self.name, system, user, schema, timeout_s)

    async def info(self) -> ModelInfo:
        kind = self.agent.kind
        return ModelInfo(self.name, f"online:{kind.provider}", None, {}, external=kind.host)
