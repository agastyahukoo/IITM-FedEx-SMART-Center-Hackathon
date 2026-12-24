import base64
import json
import secrets
from typing import Any

import pytest

from tracer.gateway.adapters.base import RawRecord
from tracer.gateway.sanitise.aliases import MemoryAliasStore
from tracer.gateway.sanitise.credentials import mask_credentials
from tracer.gateway.sanitise.pii import mask_free_text_pii, mask_pattern_pii
from tracer.gateway.sanitise.pipeline import Sanitiser
from tracer.worker.stages.prepare import screen, unsafe


def fresh(n: int = 10) -> str:
    return secrets.token_hex(n // 2 + 1)[:n]


def basic() -> str:
    return base64.b64encode(f"{fresh(6)}:{fresh(8)}".encode()).decode()


def masked(text: str) -> str:
    return mask_credentials(text, lambda value: "[SECRET-1]")[0]


def sanitised(fields: dict[str, Any], text_fields: list[str] | None = None) -> Any:
    record = RawRecord("deploy", {"file": "x"}, fields, list(fields), text_fields or [], "deploy:x")
    return Sanitiser(MemoryAliasStore()).run("INC-TEST", record)


@pytest.mark.parametrize(
    "template",
    [
        "Synthetic header Authorization: Basic {v} and more",
        "authorization:basic {v}",
        "AUTHORIZATION = Basic {v}",
        "Proxy-Authorization: Basic {v}",
        '{{"Authorization": "Basic {v}"}}',
        "header 'authorization: Token {v}'",
        "Authorization: Digest {v}",
    ],
)
def test_authorization_credentials_are_masked_in_any_scheme(template: str) -> None:
    value = basic()
    assert value not in masked(template.format(v=value))


@pytest.mark.parametrize(
    "template",
    [
        "synthetic session cookie sessionid={v}",
        "Cookie: theme=dark; sessionid={v}; csrftoken={w}",
        "Set-Cookie: sid={v}; Path=/; HttpOnly; Secure",
        "JSESSIONID={v}",
        "PHPSESSID: {v}",
        "session_id = '{v}'",
        "connect.sid={v}",
        "x-csrf-token: {v}",
    ],
)
def test_cookies_and_session_ids_are_masked_including_short_values(template: str) -> None:
    value, other = fresh(6), fresh(8)
    out = masked(template.format(v=value, w=other))
    assert value not in out and other not in out


@pytest.mark.parametrize(
    "line",
    [
        "session started for batch 09:00",
        "session_count=4",
        "cookie consent banner shown",
        "Set-Cookie header missing",
        "authorization failed for role roles/bigquery.dataViewer",
        "Path=/ Domain=example.test",
    ],
)
def test_ordinary_text_about_sessions_and_authorization_is_kept(line: str) -> None:
    assert masked(line) == line


def test_values_under_sensitive_keys_are_masked_at_any_depth() -> None:
    marker, short = basic(), fresh(5)
    result = sanitised(
        {
            "request": {"headers": {"Authorization": f"Basic {marker}", "Cookie": f"sid={short}"}},
            "config": [{"password": short}, {"retries": "3"}],
        }
    )
    text = json.dumps(result.values)
    assert marker not in text and short not in text
    assert result.values["config"][1]["retries"] == "3"
    assert result.excerpt is None or (marker not in result.excerpt and short not in result.excerpt)


def test_a_residual_secret_like_value_is_masked_in_the_record_not_only_in_the_excerpt() -> None:
    marker = secrets.token_urlsafe(30)
    result = sanitised({"summary": f"opaque value {marker} attached"})
    assert marker not in json.dumps(result.values)
    assert result.excerpt is None or marker not in result.excerpt
    assert result.excerpt_omitted_reason and "uncertain_safety" in result.excerpt_omitted_reason


@pytest.mark.parametrize(
    "path",
    [
        "/app/runs/lab/live/20261223T100911/parcel-hub/drop/2026-12-28T113400Z/vehicles.csv",
        "gs://zephyr-landing-prod/orders/2026-12-14/orders_export_20261214T090000Z.csv",
        "/tmp/parcel-hub-x7k2p9qa/drop/2026-12-28T113400Z/vehicles.csv",
    ],
)
def test_the_name_of_a_missing_file_is_evidence_and_stays(path: str) -> None:
    line = f"FileNotFoundError: [Errno 2] No such file or directory: '{path}'"
    result = sanitised({"summary": line})
    assert result.values["summary"] == line and not unsafe(line)


@pytest.mark.parametrize("place", ["{t}", "/tmp/job/{t}", "/srv/keys/{t}/20261214T090000Z", "/tmp/{t}"])
def test_a_random_value_with_slashes_or_inside_a_path_is_still_masked(place: str) -> None:
    marker = "/".join(secrets.token_urlsafe(24) for _ in range(2))
    result = sanitised({"summary": f"opaque {place.format(t=marker)} seen"})
    assert marker not in json.dumps(result.values)


def test_the_same_secret_gets_the_same_alias_within_an_incident() -> None:
    marker = basic()
    result = sanitised(
        {"a": f"Authorization: Basic {marker}", "b": f"retry with Authorization: Basic {marker}"}
    )
    alias_a = result.values["a"].split()[-1]
    assert alias_a.startswith("[SECRET-") and alias_a in result.values["b"]


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        ("row 1042 rejected: Aadhaar 4821 7734 9012", "4821 7734 9012"),
        ("row 1042 rejected: 4821-7734-9012", "4821-7734-9012"),
        ('{"aadhaar_number": "482177349012"}', "482177349012"),
        ("PAN ABCPI1234K is already registered", "ABCPI1234K"),
    ],
)
def test_indian_identity_numbers_are_masked(text: str, hidden: str) -> None:
    masked, count = mask_pattern_pii(text, lambda kind, _: f"[{kind}-1]")
    assert count == 1 and hidden not in masked and "[ID-1]" in masked


@pytest.mark.parametrize(
    "text",
    [
        "project 482177349012 exceeded its quota",
        "processed 4821773490125 bytes at 2026-12-20T09:00:00Z",
        "card 4821 7734 9012 3456",
        "job_482177349012 failed",
    ],
)
def test_ordinary_long_numbers_are_not_taken_for_an_aadhaar(text: str) -> None:
    assert mask_pattern_pii(text, lambda kind, _: f"[{kind}-1]") == (text, 0)


def test_column_types_are_not_taken_for_names() -> None:
    text = "No matching signature for operator * for argument types: STRING, FLOAT64 at [6:9]"
    assert mask_free_text_pii(text, lambda kind, _: f"[{kind}-1]") == (text, 0)


def test_an_already_masked_connection_string_stays_readable() -> None:
    raw = f"could not connect: postgres://svc:{fresh(10)}@10.2.3.4/crm"
    record = RawRecord("service_log", {}, {"error": raw}, ["error"], ["error"], "x")
    masked = Sanitiser(MemoryAliasStore()).run("i", record).values["error"]
    assert "postgres://svc:[SECRET-1]@[IP-1]/crm" in masked
    assert not unsafe(masked) and unsafe(raw)


@pytest.mark.parametrize(
    "value",
    [
        "rh_01MA9HANB9PAJ7PETKDFY42C63",
        "orchid-warehouse-sql/rev-owh-31/sql/bookings_normalise.sql",
        "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f9",
        "required task failed for the 2026-12-14T09:00:00Z batch (E8)",
    ],
)
def test_the_final_screen_keeps_system_identifiers(value: str) -> None:
    assert not unsafe(value)


@pytest.mark.parametrize(
    "template",
    [
        "Authorization: Basic {b}",
        "sessionid={s}",
        "contact {s}@example.test",
        "opaque {t}",
        "aGVsbG8v{t}/d29ybGQ=",
    ],
)
def test_the_final_screen_withholds_any_remaining_secret_or_personal_value(template: str) -> None:
    value = template.format(b=basic(), s=fresh(8), t=secrets.token_urlsafe(30))
    found: list[str] = []
    out = screen({"evidence": {"records": [{"excerpt": value}]}, "summary": "ok"}, found)
    assert found == ["evidence.records.excerpt"] and value not in json.dumps(out) and out["summary"] == "ok"
