import re
import tomllib
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

NAME = r"^[a-z0-9][a-z0-9_\-]{0,63}$"
HOST = re.compile(r"(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9\-]{0,61}[a-z0-9]")
METADATA_HOSTS = {"metadata.google.internal", "metadata.goog"}
Provider = Literal[
    "airflow",
    "bigquery",
    "cloud_logging",
    "databricks",
    "dbt",
    "github",
    "gitlab",
    "jira",
    "pagerduty",
    "servicenow",
    "snowflake",
]


class RegistryError(Exception):
    pass


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


def approved_address(value: str) -> str:
    parts = urlsplit(value)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https":
        raise ValueError("a source address must use https")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("a source address holds only a host and a path")
    try:
        ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("a source address must name a host, not an IP address")
    if not HOST.fullmatch(host) or host in METADATA_HOSTS:
        raise ValueError("a source address must name one approved host")
    if ".." in parts.path or "//" in parts.path or "%" in parts.path:
        raise ValueError("a source address has an unclear path")
    return f"https://{host}{f':{parts.port}' if parts.port else ''}{parts.path.rstrip('/')}"


class StaticToken(Strict):
    kind: Literal["token"] = "token"
    file: Path


class Basic(Strict):
    kind: Literal["basic"] = "basic"
    username: str = Field(min_length=1, max_length=200)
    file: Path


class Login(Strict):
    kind: Literal["login"] = "login"
    username: str = Field(min_length=1, max_length=200)
    file: Path


class ClientCredentials(Strict):
    kind: Literal["client_credentials"] = "client_credentials"
    client_id: str = Field(min_length=1, max_length=200)
    file: Path
    scope: str = ""


class GoogleServiceAccount(Strict):
    kind: Literal["google_service_account"] = "google_service_account"
    file: Path


class GitHubApp(Strict):
    kind: Literal["github_app"] = "github_app"
    app_id: str = Field(pattern=r"^[A-Za-z0-9.]{1,64}$")
    installation_id: int = Field(gt=0)
    file: Path


Credential = Annotated[
    StaticToken | Basic | Login | ClientCredentials | GoogleServiceAccount | GitHubApp,
    Field(discriminator="kind"),
]


class Limits(Strict):
    deadline_s: float = Field(default=45, gt=0, le=300)
    request_timeout_s: float = Field(default=10, gt=0, le=60)
    requests: int = Field(default=200, ge=1, le=2000)
    pages: int = Field(default=10, ge=1, le=100)
    records: int = Field(default=2000, ge=1, le=20000)
    response_bytes: int = Field(default=16_000_000, ge=1024, le=64_000_000)
    total_bytes: int = Field(default=50_000_000, ge=1024, le=200_000_000)
    retries: int = Field(default=3, ge=0, le=5)
    quota_reserve: int = Field(default=50, ge=0, le=10000)
    files: int = Field(default=20, ge=0, le=100)


class Source(Strict):
    name: str = Field(pattern=NAME)
    provider: Provider
    project: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,99}$")
    environment: str = Field(min_length=1, max_length=80)
    base_url: str
    web_url: str = ""
    api_version: str = ""
    enabled: bool = True
    lookback_h: int = Field(default=48, ge=1, le=1080)
    stale_after_min: int | None = Field(default=None, ge=1)
    credential: Credential
    limits: Limits = Limits()
    resources: dict[str, Any]

    @field_validator("base_url")
    @classmethod
    def base_address(cls, value: str) -> str:
        return approved_address(value)

    @field_validator("web_url")
    @classmethod
    def web_address(cls, value: str) -> str:
        return approved_address(value) if value else ""

    @field_validator("environment")
    @classmethod
    def named_environment(cls, value: str) -> str:
        if value.strip().casefold() in {"", "unknown", "none", "null", "unspecified"}:
            raise ValueError("a source must name its environment")
        return value

    @property
    def host(self) -> str:
        return urlsplit(self.base_url).netloc


class Registry(Strict):
    sources: tuple[Source, ...] = ()

    @model_validator(mode="after")
    def distinct(self) -> "Registry":
        names = [s.name for s in self.sources]
        if len(names) != len(set(names)):
            raise ValueError("two sources share a name")
        return self

    def projects(self) -> list[str]:
        return sorted({s.project for s in self.sources if s.enabled})

    def serving(self, project: str, environment: str | None) -> list[Source]:
        mine = [s for s in self.sources if s.enabled and s.project.casefold() == project.casefold()]
        named = {s.environment.casefold() for s in mine}
        if environment is None:
            if len(named) > 1:
                raise RegistryError(
                    "the alert names no environment and this project has sources in several environments"
                )
            return mine
        return [s for s in mine if s.environment.casefold() == environment.casefold()]


def load_registry(path: Path | None) -> Registry:
    if path is None:
        return Registry()
    try:
        return Registry.model_validate(tomllib.loads(path.read_text()))
    except (OSError, UnicodeDecodeError) as error:
        raise RegistryError(f"the source registry could not be opened ({type(error).__name__})") from error
    except tomllib.TOMLDecodeError as error:
        raise RegistryError("the source registry is not valid TOML") from error
    except ValidationError as error:
        said = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in error.errors())
        raise RegistryError(f"the source registry is not valid: {said}") from error
