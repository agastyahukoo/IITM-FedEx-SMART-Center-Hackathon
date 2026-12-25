import json
from typing import Any

import pytest

from tests.fakes import RoleScriptedClient
from tests.repair_kit import HARBOR, Files, Lab, files_for
from tracer.gateway.adapters.base import RawRecord
from tracer.gateway.sanitise.aliases import MemoryAliasStore
from tracer.gateway.sanitise.pipeline import PLACEHOLDER, Sanitised, Sanitiser
from tracer.gateway.sanitise.text import WITHHELD
from tracer.worker.privacy import screen


def clean(fields: dict[str, Any], text_fields: list[str] | None = None) -> Sanitised:
    record = RawRecord(
        source_type="deployment_event",
        locator={},
        origin_key="deploy:x",
        fields=fields,
        allow=list(fields),
        text_fields=text_fields or [],
    )
    return Sanitiser(MemoryAliasStore()).run("INC-SECRETS", record)


def config_change(setting: str, before: Any, after: Any) -> dict[str, Any]:
    return {
        "deploy_id": "dep-7701",
        "target": HARBOR.stage,
        "kind": "config",
        "setting": setting,
        "previous_value": before,
        "new_value": after,
        "deployed_at": "2026-12-14T08:50:00Z",
        "summary": f"rotated {setting} from {before} to {after}",
    }


SECRETS = [
    ("two integers", 918273645, 564738291),
    ("two decimals", 90817.26354, 61524.31425),
    ("text", "cnry-9f1e-old", "cnry-2b7d-new"),
    ("a switch", True, False),
    ("lists", [771122334, "cnry-list-a"], [441155667, "cnry-list-b"]),
    ("nested", {"pin": 550066117, "parts": ["cnry-n1"]}, {"pin": 330044558, "parts": ["cnry-n2"]}),
]


def scalars(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [s for v in value.values() for s in scalars(v)]
    if isinstance(value, list):
        return [s for v in value for s in scalars(v)]
    return [] if value is None or isinstance(value, bool) else [str(value)]


@pytest.mark.parametrize(("before", "after"), [s[1:] for s in SECRETS], ids=[s[0] for s in SECRETS])
def test_a_credential_setting_is_masked_whatever_its_type(before: Any, after: Any) -> None:
    result = clean(config_change("db_password", before, after), ["summary"])
    for name in ("previous_value", "new_value"):
        assert isinstance(result.values[name], str) and PLACEHOLDER.fullmatch(result.values[name])
    assert result.values["previous_value"] != result.values["new_value"]
    for canary in [*scalars(before), *scalars(after)]:
        assert canary not in json.dumps(result.values) and canary not in (result.excerpt or "")


@pytest.mark.parametrize(
    "value", [7291834650, 7291834650.25, "cnry-direct", True, [7291834650], {"a": 7291834650}]
)
@pytest.mark.parametrize(
    "key", ["password", "db_password", "api_key", "client-secret", "accessToken", "Credentials"]
)
def test_a_value_under_a_secret_key_is_masked_whatever_its_type(key: str, value: Any) -> None:
    result = clean({"resource": {"name": "x", key: value}})
    masked = result.values["resource"][key]
    assert isinstance(masked, str) and PLACEHOLDER.fullmatch(masked)
    assert "7291834650" not in json.dumps(result.values) and "cnry" not in json.dumps(result.values)


@pytest.mark.parametrize(
    "name",
    [
        "db_password",
        "DB_PASSWORD",
        "dbPassword",
        "spark.hadoop.secret.key",
        "vault/db/password",
        "client secret",
    ],
)
def test_a_setting_is_recognised_however_its_name_is_written(name: str) -> None:
    result = clean(config_change(name, 918273645, 564738291), ["summary"])
    assert "918273645" not in json.dumps(result.values) and "564738291" not in json.dumps(result.values)


def test_nothing_is_invented_for_an_absent_value() -> None:
    values = clean({"setting": "db_password", "previous_value": None, "new_value": 918273645}).values
    assert values["previous_value"] is None and PLACEHOLDER.fullmatch(values["new_value"])
    assert "new_value" not in clean({"setting": "db_password", "previous_value": None}).values


def test_equal_secrets_stay_recognisably_equal() -> None:
    values = clean({"setting": "db_password", "previous_value": 918273645, "new_value": 918273645}).values
    assert values["previous_value"] == values["new_value"]


@pytest.mark.parametrize("forged", ["[SECRET-cnry-4417]", "[SECRET-9]", "[SECRET-9] cnry-4417", "[EMAIL-3]"])
def test_an_alias_written_by_the_source_is_not_trusted(forged: str) -> None:
    values = clean({"setting": "db_password", "previous_value": 1, "new_value": forged}).values
    assert "cnry-4417" not in json.dumps(values) and values["new_value"] != forged
    assert PLACEHOLDER.fullmatch(values["new_value"])
    direct = clean({"resource": {"password": forged}}).values["resource"]["password"]
    assert PLACEHOLDER.fullmatch(direct) and direct != forged
    said = clean({"summary": f"password={forged.replace(' ', '-')}"}, ["summary"]).values["summary"]
    assert "cnry-4417" not in said


@pytest.mark.parametrize(
    ("setting", "before", "after"),
    [
        ("max_workers", 4, 8),
        ("memory_limit_mb", 4096, 2048),
        ("api_timeout_s", 30.5, 5.25),
        ("strict_mode", True, False),
        ("max_tokens", 4096, 1024),
        ("token_bucket_size", 100, 20),
        ("password_min_length", 12, 16),
        ("api_key_rotation_days", 90, 30),
        ("pass_threshold", 0.95, 0.5),
        ("passenger_count", 4, 6),
        ("partition_key_count", 12, 24),
    ],
)
def test_ordinary_settings_keep_their_type_and_value(setting: str, before: Any, after: Any) -> None:
    values = clean(config_change(setting, before, after), ["summary"]).values
    assert values["previous_value"] == before and type(values["previous_value"]) is type(before)
    assert values["new_value"] == after and type(values["new_value"]) is type(after)
    assert values["summary"] == f"rotated {setting} from {before} to {after}"


def test_code_and_log_lines_follow_the_same_rule() -> None:
    lines = {
        "1": "db_password: 918273645",
        "2": '"api_key": 564738291,',
        "3": "token_bucket_size: 1000",
        "4": "api_key_rotation_seconds = 7776000",
        "5": "warehouse_partition_key = 'order_day'",
    }
    kept = clean({"lines": lines}).values["lines"]
    assert "918273645" not in kept["1"] and "564738291" not in kept["2"]
    assert {n: kept[n] for n in "345"} == {n: lines[n] for n in "345"}


def test_the_export_check_covers_values_that_are_not_text() -> None:
    found: list[str] = []
    checked = screen(
        {
            "records": [
                {
                    "values": {
                        "setting": "db_password",
                        "previous_value": 918273645,
                        "new_value": "[SECRET-2]",
                    }
                },
                {"values": {"password": 918273645, "nested": {"api_key": [1, 2]}}},
                {"values": {"setting": "max_workers", "previous_value": 4, "new_value": 8, "attempt": 3}},
            ],
            "tokens": {"input": 4, "output": 5},
            "token_counts": "reported",
        },
        found,
    )
    first, second, third = (r["values"] for r in checked["records"])
    assert first["previous_value"] == WITHHELD and first["new_value"] == "[SECRET-2]"
    assert second["password"] == WITHHELD and second["nested"]["api_key"] == WITHHELD
    assert third == {"setting": "max_workers", "previous_value": 4, "new_value": 8, "attempt": 3}
    assert checked["tokens"] == {"input": 4, "output": 5} and checked["token_counts"] == "reported"
    assert len(found) == 3


def with_change(setting: str, before: Any, after: Any, error: str) -> Any:
    def change(files: Files) -> None:
        for name in ("contracts.json", "service_health.json"):
            files.pop(name, None)
        files["schema_snapshots.json"]["snapshots"] = []
        files["api_attempts.jsonl"] = []
        files["deployments.json"]["deployments"] = [config_change(setting, before, after)]
        failed = [r for r in files["pipeline_runs.json"]["runs"] if r["status"] == "failed"]
        for run in failed:
            run["error"], run["warehouse_job_id"] = error, None

    return change


@pytest.mark.parametrize(("before", "after"), [s[1:] for s in SECRETS if s[0] != "a switch"])
def test_no_published_surface_carries_a_credential(
    lab: Lab, capfd: pytest.CaptureFixture[str], before: Any, after: Any
) -> None:
    change = with_change("db_password", before, after, "password authentication failed for user loader")
    model = RoleScriptedClient({})
    seen = lab.investigate(files_for("contract_drift", "secret-rotation", change), "secret-rotation", model)
    logs = "".join(capfd.readouterr())
    records = [r for r in seen.records("deployment_event") if r["values"].get("setting") == "db_password"]
    assert records, "the change itself must still be evidence"
    for record in records:
        assert PLACEHOLDER.fullmatch(record["values"]["previous_value"])
        assert PLACEHOLDER.fullmatch(record["values"]["new_value"])
    assert model.calls and HARBOR.stage in seen.surfaces["model payloads"]
    for canary in [*scalars(before), *scalars(after)]:
        for surface, text in {**seen.surfaces, "logs": logs}.items():
            assert canary not in text, f"{surface} shows a credential"
    change_shown = seen.advice.get("proposed_change")
    assert change_shown is None or change_shown.get("setting") != "db_password"


def test_an_ordinary_setting_still_yields_a_rollback(lab: Lab) -> None:
    change = with_change("memory_limit_mb", 4096, 512, "container killed: memory limit exceeded (OOMKilled)")
    seen = lab.investigate(files_for("contract_drift", "limit-cut", change), "limit-cut")
    values = seen.records("deployment_event")[0]["values"]
    assert (values["previous_value"], values["new_value"]) == (4096, 512)
    assert seen.diagnosis["failure_class"] == "infra_config"
    assert "4096" in seen.advice["proposed_change"]["diff"]
