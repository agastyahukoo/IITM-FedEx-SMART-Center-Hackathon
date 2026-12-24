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

CONFIG_PATH = Path(os.environ.get("TRACER_CONFIG", "config/tracer.toml"))


class BundlesConfig(BaseModel):
    root: Path = Path("/bundles")
    imports: Path = Path("/imports")
    rescan_s: int = 10
    mappings_dir: Path = Path("config/source_mappings")


class LiveConfig(BaseModel):
    root: Path | None = None
    sources: dict[str, Path] = {}
    snapshots: Path = Path("/snapshots")
    max_files: int = 2000
    max_bytes: int = 50_000_000


class MonitorConfig(BaseModel):
    """The scheduled check of the live sources. 0 seconds turns it off, and alerts then start every run."""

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
    startup_wait_s: float = 180.0


class ManagerConfig(BaseModel):
    url: str = "http://models:8090"
    listen: str = "127.0.0.1"
    ollama_url: str = "http://ollama:11434"
    catalog_path: Path = Path("config/model_catalog.toml")
    model_dir: Path = Path("/root/.ollama")
    search_proxy: str = ""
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
    role_wait_s: dict[str, float] = {"planner": 120, "diagnostician": 240, "adviser": 150, "narrator": 120}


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
    max_body_bytes: int = 262144
    tolerance_s: int = 300


class GatewayConfig(BaseModel):
    url: str = "http://gateway:8081"
    listen: str = "127.0.0.1"
    startup_wait_s: float = 120.0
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


class AuthConfig(BaseModel):
    listen: str = "127.0.0.1"
    bind: str = "127.0.0.1"
    demo_mode: bool = False
    session_hours: int = Field(default=8, ge=1, le=24)
    idle_minutes: int = Field(default=30, ge=1, le=720)
    login_attempts: int = Field(default=5, ge=1, le=100)
    login_window_s: int = Field(default=300, ge=10, le=86400)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TRACER_", env_nested_delimiter="__", extra="ignore")

    mode: Literal["bundle", "live"] = "bundle"
    milestone: Literal[1, 2] = 2
    bundles: BundlesConfig = BundlesConfig()
    live: LiveConfig = LiveConfig()
    monitor: MonitorConfig = MonitorConfig()
    model: ModelConfig = ModelConfig()
    manager: ManagerConfig = ManagerConfig()
    budget: BudgetConfig = BudgetConfig()
    traversal: TraversalConfig = TraversalConfig()
    anomaly: AnomalyConfig = AnomalyConfig()
    grouping: GroupingConfig = GroupingConfig()
    observe: ObserveConfig = ObserveConfig()
    history: HistoryConfig = HistoryConfig()
    patch: PatchConfig = PatchConfig()
    webhook: WebhookConfig = WebhookConfig()
    gateway: GatewayConfig = GatewayConfig()
    db: DbConfig = DbConfig()
    auth: AuthConfig = AuthConfig()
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

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources: list[PydanticBaseSettingsSource] = [init_settings, env_settings, file_secret_settings]
        if CONFIG_PATH.exists():
            sources.append(TomlConfigSettingsSource(settings_cls, toml_file=CONFIG_PATH))
        return tuple(sources)


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reload_settings(**overrides: Any) -> Settings:
    get_settings.cache_clear()
    return Settings(**overrides)
