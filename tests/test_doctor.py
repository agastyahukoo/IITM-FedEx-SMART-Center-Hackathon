from eval.doctor import env_checks, version_of
from tracer.api.deps import DEFAULT_PASSWORD


def failing(env: dict[str, str]) -> list[str]:
    return [check.name for check in env_checks(env, True) if check.required and not check.ok]


def test_default_passwords_fail_only_on_a_network_bind() -> None:
    assert failing({}) == []
    assert failing({"BIND": "0.0.0.0"}) == ["Passwords for a network bind"]
    assert failing(
        {"BIND": "0.0.0.0", "DEMO_REVIEWER": "r:long and new", "ADMIN_ACCOUNT": f"a:{DEFAULT_PASSWORD}"}
    ) == ["Passwords for a network bind"]
    assert (
        failing(
            {"BIND": "0.0.0.0", "DEMO_REVIEWER": "r:long and new", "ADMIN_ACCOUNT": "a:also long and new"}
        )
        == []
    )


def test_missing_digest_is_a_note_not_a_failure() -> None:
    notes = {check.name: check for check in env_checks({"EVAL_LOCK": "true"}, False)}
    assert not notes["Model digest"].ok and not notes["Model digest"].required
    assert "Model digest" not in {check.name for check in env_checks({"MODEL_ENABLED": "false"}, True)}


def test_version_parsing() -> None:
    assert version_of("v22.23.5") == (22, 23) and version_of(None) == (0, 0)
