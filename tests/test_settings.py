from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from tracer.common.settings import Settings, get_settings


@pytest.mark.parametrize(("raw", "expected"), [("1", 1), ("2", 2), (" 2 ", 2)])
def test_milestone_is_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: int
) -> None:
    monkeypatch.setenv("TRACER_MILESTONE", raw)
    assert Settings().milestone == expected


@pytest.mark.parametrize("raw", ["", "0", "3", "1.0", "2.0", "true", "one", "+1"])
def test_milestone_refuses_other_environment_values(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv("TRACER_MILESTONE", raw)
    with pytest.raises(ValidationError, match="milestone must be 1 or 2"):
        Settings()


@pytest.mark.parametrize("value", [True, False, 1.0, 2.0, 0, 3, None])
def test_milestone_refuses_other_explicit_values(value: object) -> None:
    with pytest.raises(ValidationError, match="milestone must be 1 or 2"):
        Settings(milestone=value)


def test_milestone_default_explicit_value_and_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TRACER_MILESTONE", raising=False)
    assert Settings().milestone == 2
    assert Settings(milestone=1).milestone == 1
    monkeypatch.setenv("TRACER_MILESTONE", "1")
    assert Settings().milestone == 1
    assert Settings(milestone=2).milestone == 2


def test_cached_settings_are_isolated_from_later_environment_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("TRACER_MILESTONE", "1")
    first = get_settings()
    monkeypatch.setenv("TRACER_MILESTONE", "2")
    assert get_settings().milestone == first.milestone == 1
    get_settings.cache_clear()
    assert get_settings().milestone == 2
    get_settings.cache_clear()


def test_internal_services_listen_on_loopback_unless_compose_opts_in() -> None:
    settings = Settings()
    assert settings.gateway.listen == "127.0.0.1" and settings.manager.listen == "127.0.0.1"
    compose = yaml.safe_load((Path(__file__).resolve().parent.parent / "compose.yaml").read_text())
    assert compose["services"]["gateway"]["environment"]["TRACER_GATEWAY__LISTEN"] == "0.0.0.0"
    assert compose["services"]["models"]["environment"]["TRACER_MANAGER__LISTEN"] == "0.0.0.0"
    assert "ports" not in compose["services"]["gateway"] and "ports" not in compose["services"]["models"]
