import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)
from sqlalchemy.engine import make_url

from tracer.common.secret_files import SecretFileSource, secret_paths

CONFIG_PATH = Path(os.environ.get("TRACER_CONFIG", "config/tracer.toml"))


class BundlesConfig(BaseModel):
    root: Path = Path("/bundles")
    imports: Path = Path("/imports")
    rescan_s: int = 10
    mappings_dir: Path = Path("config/source_mappings")


class LiveConfig(BaseModel):
    root: Path | None = None
    sources: dict[str, Path] = {}
    source_environments: dict[str, str] = {}
    snapshots: Path = Path("/snapshots")
    max_files: int = 2000
    max_bytes: int = 50_000_000


class ConnectorsConfig(BaseModel):
    registry: Path | None = None
    proxy: str = ""
    direct_egress: bool = False
    authority: Path | None = None
    deadline_s: float = Field(default=90, gt=0, le=600)
    at_once: int = Field(default=4, ge=1, le=32)
    breaker_failures: int = Field(default=3, ge=1, le=20)
    breaker_cool_s: float = Field(default=60, ge=1, le=3600)


class IntakeConfig(BaseModel):
    registry: Path | None = None


class MonitorConfig(BaseModel):
    interval_s: float = 0
    recent_h: int = 24
    min_calls: int = 5


class ModelConfig(BaseModel):
    profile: Literal["qwen3-8b", "qwen3-4b"] = "qwen3-8b"
    name: str = "qwen3:8b-q4_K_M"
    digest: str = ""
    url: str = "http://ollama:11434"
    seed: int = 42
    temperature: float = 0.2
    num_ctx: int = 8192
    thinking: bool = False
    enabled: bool = True
    use: Literal["full", "focused"] = "full"
    startup_wait_s: float = 180.0
    in_flight: int = Field(default=1, ge=1, le=64)


class OnlineConfig(BaseModel):
    available: bool = False
    effort: Literal["low", "medium", "high"] = "low"
    thinking_tokens: int = Field(default=6000, ge=0, le=60000)


class ServersConfig(BaseModel):
    """Model servers that people run themselves, such as llama.cpp and vLLM."""

    addresses: list[str] = []
    custom: bool = False
    key: SecretStr = SecretStr("")


class EgressConfig(BaseModel):
    """Domains Tracer may reach. Entries here are fixed; with `editable`, Settings can add more."""

    allowed: list[str] = []
    listed: str = ""
    editable: bool = True

    @property
    def fixed(self) -> list[str]:
        """Both spellings: a JSON list, and the comma-separated text the proxy container also reads."""
        return [*self.allowed, *self.listed.replace(",", " ").split()]


class WorkerConfig(BaseModel):
    slots: int = Field(default=1, ge=1, le=64)
    per_project: int = Field(default=2, ge=1, le=64)
    max_claims: int = Field(default=5, ge=1, le=100)
    lease_s: int = Field(default=90, ge=6, le=600)
    poll_s: float = Field(default=2.0, gt=0)
    drain_s: float = Field(default=30.0, ge=0)
    alive_file: Path | None = None


class ManagerConfig(BaseModel):
    url: str = "http://models:8090"
    listen: str = "127.0.0.1"
    port: int = Field(default=8090, ge=1, le=65535)
    ollama_url: str = "http://ollama:11434"
    catalog_path: Path = Path("config/model_catalog.toml")
    model_dir: Path = Path("/root/.ollama")
    search_proxy: str = ""
    start_ollama: bool = False
    ollama_program: Path | None = None
    agents: bool = False
    verify_timeout_s: float = 240
    pull_idle_timeout_s: float = 120


class BudgetConfig(BaseModel):
    wall_clock_s: int = 900
    reserve_s: int = 90
    source_attempts: int = 48
    in_flight: int = 4
    request_timeout_s: float = 10
    model_calls: int = 6
    input_tokens: int = 24000
    output_tokens: int = 4000
    returns: int = 2
    role_wait_s: dict[str, float] = {
        "planner": 120,
        "diagnostician": 240,
        "adviser": 150,
        "lead": 300,
        "narrator": 120,
    }


class TraversalConfig(BaseModel):
    max_hops: int = 6
    max_nodes: int = 80


class AnomalyConfig(BaseModel):
    history: int = 14
    min_points: int = 7
    z_threshold: float = 3.5
    least_share: float = 0.05
    materiality: dict[str, float] = {"default": 1.0, "row_count": 10.0, "null_rate": 0.02}


class ObserveConfig(BaseModel):
    error_rate: float = 0.2
    quota_ratio: float = 0.9
    stall_grace_min: int = 30
    window_min: int = 180
    recovery_successes: int = 3


class GroupingConfig(BaseModel):
    propagation_delay_min: dict[str, int] = {"default": 30, "data": 30, "control": 15, "deployment": 60}


class HistoryConfig(BaseModel):
    max_candidates: int = 3


class PatchConfig(BaseModel):
    max_changed_lines: int = 10
    max_files: int = 2


class WebhookConfig(BaseModel):
    project: str | None = None
    max_body_bytes: int = 262144
    tolerance_s: int = 300


class GatewayConfig(BaseModel):
    project_aliases: dict[str, str] = {}
    environment_aliases: dict[str, str] = {}
    url: str = "http://gateway:8081"
    listen: str = "127.0.0.1"
    port: int = Field(default=8081, ge=1, le=65535)
    startup_wait_s: float = 120.0
    reconnect_s: float = Field(default=60.0, ge=0)
    max_lookback_h: int = 168
    history_lookback_h: int = 17520
    baseline_lookback_h: int = 1080
    max_record_bytes: int = 65536
    limit_cap: int = 50


class DbConfig(BaseModel):
    api_url: SecretStr = SecretStr("postgresql+psycopg://app_api:app_api@localhost:5432/tracer")
    worker_url: SecretStr = SecretStr("postgresql+psycopg://app_worker:app_worker@localhost:5432/tracer")
    gateway_url: SecretStr = SecretStr("postgresql+psycopg://app_gateway:app_gateway@localhost:5432/tracer")
    migrator_url: SecretStr = SecretStr("postgresql+psycopg://migrator:migrator@localhost:5432/tracer")
    models_url: SecretStr = SecretStr("postgresql+psycopg://app_models:app_models@localhost:5432/tracer")
    retention_url: SecretStr = SecretStr(
        "postgresql+psycopg://app_retention:app_retention@localhost:5432/tracer"
    )


class OidcConfig(BaseModel):
    issuer: str = ""
    client_id: str = ""
    client_secret: SecretStr = SecretStr("")
    scopes: str = "openid profile"
    label: str = "single sign-on"
    provisioned_only: bool = True
    algorithms: list[str] = ["RS256", "PS256", "ES256"]
    leeway_s: int = Field(default=60, ge=0, le=300)
    login_ttl_s: int = Field(default=600, ge=60, le=1800)
    timeout_s: float = 10
    proxy: str = ""
    authority: Path | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.issuer and self.client_id)


class TransportConfig(BaseModel):
    mode: Literal["plain", "tls", "mesh"] = "plain"
    certificate: Path | None = None
    key: Path | None = None
    authority: Path | None = None


class StorageConfig(BaseModel):
    encryption: Literal["none", "managed", "customer_managed"] = "none"
    key_reference: str = ""


class AuthConfig(BaseModel):
    listen: str = "127.0.0.1"
    port: int = Field(default=8080, ge=1, le=65535)
    public_url: str = "http://127.0.0.1:8080"
    local_login: Literal["all", "admin", "off"] = "all"
    trusted_proxies: str = ""
    bind: str = "127.0.0.1"
    demo_mode: bool = False
    session_hours: int = Field(default=8, ge=1, le=24)
    idle_minutes: int = Field(default=30, ge=1, le=720)
    login_attempts: int = Field(default=5, ge=1, le=100)
    login_window_s: int = Field(default=300, ge=10, le=86400)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TRACER_", env_nested_delimiter="__", extra="ignore", hide_input_in_errors=True
    )

    deployment: Literal["demo", "production"] = "demo"
    mode: Literal["bundle", "live"] = "bundle"
    milestone: Literal[1, 2] = 2
    bundles: BundlesConfig = BundlesConfig()
    live: LiveConfig = LiveConfig()
    connectors: ConnectorsConfig = ConnectorsConfig()
    intake: IntakeConfig = IntakeConfig()
    monitor: MonitorConfig = MonitorConfig()
    model: ModelConfig = ModelConfig()
    online: OnlineConfig = OnlineConfig()
    servers: ServersConfig = ServersConfig()
    egress: EgressConfig = EgressConfig()
    worker: WorkerConfig = WorkerConfig()
    manager: ManagerConfig = ManagerConfig()
    budget: BudgetConfig = BudgetConfig()
    traversal: TraversalConfig = TraversalConfig()
    anomaly: AnomalyConfig = AnomalyConfig()
    grouping: GroupingConfig = GroupingConfig()
    observe: ObserveConfig = ObserveConfig()
    history: HistoryConfig = HistoryConfig()
    patch: PatchConfig = PatchConfig()
    webhook: WebhookConfig = WebhookConfig()
    oidc: OidcConfig = OidcConfig()
    gateway: GatewayConfig = GatewayConfig()
    db: DbConfig = DbConfig()
    auth: AuthConfig = AuthConfig()
    transport: TransportConfig = TransportConfig()
    storage: StorageConfig = StorageConfig()
    gateway_token: SecretStr = SecretStr("dev-gateway-token")
    webhook_secret: SecretStr = SecretStr("dev-webhook-secret")
    session_secret: SecretStr = SecretStr("dev-session-secret")
    runs_dir: Path = Path("runs")
    playbooks_dir: Path = Path("playbooks")
    prompts_dir: Path = Path("prompts")
    ui_dir: Path = Path("ui/dist")
    secure_cookies: bool = False
    eval_lock: bool = False
    offline: bool = False
    internal_token: SecretStr = SecretStr("dev-internal-token")
    connection_key: SecretStr = SecretStr("")
    connection_key_previous: SecretStr = SecretStr("")
    scim_token: SecretStr = SecretStr("")
    load_in_background: bool = False
    setup_token: SecretStr = SecretStr("")
    metrics_token: SecretStr = SecretStr("")
    gateway_token_previous: SecretStr = SecretStr("")
    webhook_secret_previous: SecretStr = SecretStr("")
    session_secret_previous: SecretStr = SecretStr("")
    internal_token_previous: SecretStr = SecretStr("")

    @field_validator("milestone", mode="before")
    @classmethod
    def milestone_value(cls, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int | str):
            raise ValueError("milestone must be 1 or 2")
        if isinstance(value, str):
            value = value.strip()
            if value not in ("1", "2"):
                raise ValueError("milestone must be 1 or 2")
            return int(value)
        if value not in (1, 2):
            raise ValueError("milestone must be 1 or 2")
        return value

    @property
    def locked(self) -> bool:
        return self.eval_lock and bool(self.model.digest)

    def held_secrets(self) -> list[str]:
        found = []
        for path in secret_paths(type(self)):
            value: Any = self
            for name in path:
                value = getattr(value, name)
            secret = value.get_secret_value()
            found.append(secret)
            if "://" in secret and (password := make_url(secret).password):
                found.append(str(password))
        return sorted({secret for secret in found if secret}, key=len, reverse=True)

    def accepted(self, name: str) -> list[str]:
        held = [getattr(self, name), getattr(self, f"{name}_previous")]
        return [value for secret in held if (value := secret.get_secret_value())]

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources: list[PydanticBaseSettingsSource] = [
            init_settings,
            env_settings,
            SecretFileSource(settings_cls),
            file_secret_settings,
        ]
        if CONFIG_PATH.exists():
            sources.append(TomlConfigSettingsSource(settings_cls, toml_file=CONFIG_PATH))
        return tuple(sources)


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reload_settings(**overrides: Any) -> Settings:
    get_settings.cache_clear()
    return Settings(**overrides)
