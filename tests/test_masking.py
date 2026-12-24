import pytest

from tracer.gateway.sanitise.credentials import mask_credentials, mask_secret_fields
from tracer.gateway.sanitise.pii import mask_free_text_pii, mask_pattern_pii


def credentials(text: str) -> str:
    return mask_credentials(text, lambda value: "[SECRET-1]")[0]


def pii(text: str) -> str:
    return mask_pattern_pii(text, lambda kind, value: f"[{kind}-1]")[0]


@pytest.mark.parametrize(
    ("line", "leaked"),
    [
        ("DB_PASS=hunter2secret", "hunter2secret"),
        ("export API_TOKEN=abcd1234efgh", "abcd1234efgh"),
        ("export DB_PASSWORD='s3cr3t-value'", "s3cr3t-value"),
        ("STRIPE_SECRET_KEY=sk_live_abc123", "sk_live_abc123"),
        ("SERVICE_PWD: topsecretpw", "topsecretpw"),
        ("AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE"),
        ("db_pass=letmein99", "letmein99"),
        (
            '"private_key_id": "0123456789abcdef0123456789abcdef01234567"',
            "0123456789abcdef0123456789abcdef01234567",
        ),
        ("private_key_id=ab12cd34ef56ab12cd34", "ab12cd34ef56ab12cd34"),
        ("job failed; auth_token=Zx81QpLm0aa retrying", "Zx81QpLm0aa"),
    ],
)
def test_env_style_and_key_id_secrets_are_masked(line: str, leaked: str) -> None:
    assert leaked not in credentials(line)


@pytest.mark.parametrize(
    "line",
    [
        "primary_key=order_id",
        "partition_key: event_date",
        "KEY_COLUMN=null",
        "cache_key=none",
        "rows loaded: 120",
        "token_count=",
    ],
)
def test_structural_key_names_and_empty_values_are_kept(line: str) -> None:
    assert credentials(line) == line


@pytest.mark.parametrize(
    "number",
    [
        "+91 98200 12345",
        "+44 20 7946 0958",
        "+1 415-555-0132",
        "+49 30 901820",
        "+971 50 123 4567",
        "+919820012345",
    ],
)
def test_international_phone_numbers_are_masked(number: str) -> None:
    masked = pii(f"call {number} for access")
    assert number not in masked
    assert "[PHONE-1]" in masked


@pytest.mark.parametrize(
    "line",
    [
        "run took 12 minutes",
        "rows=1200 bytes=34567",
        "version 1.2.3",
        "ts 2024-05-01T10:00:00+05:30",
        "a+b=3",
    ],
)
def test_ordinary_numbers_are_not_masked_as_phones(line: str) -> None:
    assert pii(line) == line


def test_concurrent_masking_is_consistent() -> None:
    from concurrent.futures import ThreadPoolExecutor

    lines = [f"ACCESS_TOKEN=synthetic-example-{n}" for n in range(64)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(credentials, lines))
    assert all("[SECRET-1]" in s and "synthetic-example" not in s for s in results)


@pytest.mark.parametrize(
    "record",
    [
        {"setting": "db_password", "previous_value": "hunter2-old", "new_value": "rotated-9x"},
        {"changes": [{"name": "API_TOKEN", "value": "plain-token-value"}]},
        {"parameter": "client.secret", "current_value": "abc-123-def"},
    ],
)
def test_values_of_credential_settings_are_masked(record: dict[str, object]) -> None:
    masked, count = mask_secret_fields(record, lambda v: "[SECRET-1]")
    assert count >= 1
    assert not any(word in str(masked) for word in ("hunter2", "rotated", "plain-token", "abc-123"))


@pytest.mark.parametrize(
    "record",
    [
        {"setting": "max_workers", "previous_value": "4", "new_value": "8"},
        {"key": "partition_key", "value": "order_id"},
        {"name": "passenger_count", "value": "12"},
    ],
)
def test_values_of_ordinary_settings_are_kept(record: dict[str, object]) -> None:
    assert mask_secret_fields(record, lambda v: "[SECRET-1]") == (record, 0)


@pytest.mark.parametrize(
    "text", ["Unrecognized name: weight_g at [18:17]", "column cust.name cannot be resolved"]
)
def test_code_identifiers_are_not_masked_as_names(text: str) -> None:
    assert mask_free_text_pii(text, lambda kind, value: f"[{kind}-1]") == (text, 0)


def test_person_names_in_free_text_are_still_masked() -> None:
    masked, count = mask_free_text_pii(
        "Ticket raised by Maria Gonzalez about refunds", lambda k, v: f"[{k}-1]"
    )
    assert count == 1 and "Maria" not in masked
