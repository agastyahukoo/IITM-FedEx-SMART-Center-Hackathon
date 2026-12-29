import base64
import json
import re
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from joserfc.jwk import RSAKey

from tests.connector_kit import SECRET, VENDORS, config, cutoff, registry_file, together
from tests.helpers import ROOT
from tracer.common.settings import ConnectorsConfig
from tracer.gateway.connectors.__main__ import main
from tracer.gateway.connectors.base import as_of
from tracer.gateway.connectors.client import (
    Breaker,
    Operation,
    ReadOnlyClient,
    Session,
)
from tracer.gateway.connectors.credentials import ACCEPTED, Credentials
from tracer.gateway.connectors.faults import (
    BudgetSpent,
    DeadlinePassed,
    Denied,
    LimitReached,
    Malformed,
    Offline,
    QuotaReached,
    Refused,
)
from tracer.gateway.connectors.gather import PROVIDERS, Connectors, checked, destinations
from tracer.gateway.connectors.registry import RegistryError, Source, load_registry

LIST = Operation("list", "/items")
Answer = Any


def source(folder: Path, name: str = "airflow", **more: Any) -> Source:
    path = registry_file(folder, VENDORS[name]().source, **more)
    [found] = load_registry(path).sources
    return found


def client(folder: Path, answer: Answer, session: Session | None = None, **more: Any) -> ReadOnlyClient:
    held = session or Session(time.monotonic() + 30, wait=lambda seconds: False)
    return ReadOnlyClient(source(folder, **more), held, transport=httpx.MockTransport(answer))


def replies(*answers: httpx.Response) -> Answer:
    left = list(answers)
    return lambda request: left.pop(0) if len(left) > 1 else left[0]


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_an_operation_that_could_write_cannot_be_declared(method: str) -> None:
    with pytest.raises(ValueError, match="not a read operation"):
        Operation("change", "/items", method)


def test_a_redirect_is_never_followed(tmp_path: Path) -> None:
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://elsewhere.example.net/items"})

    with pytest.raises(Denied, match="not followed"):
        client(tmp_path, answer).read(LIST)
    assert seen == ["airflow.example.com"]


@pytest.mark.parametrize("part", ["", ".", ".."])
def test_an_address_part_cannot_climb(tmp_path: Path, part: str) -> None:
    with pytest.raises(Malformed):
        client(tmp_path, replies(httpx.Response(200))).read(Operation("one", "/items/{id}"), {"id": part})


def test_an_address_part_is_escaped(tmp_path: Path) -> None:
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(200, json={})

    client(tmp_path, answer).read(Operation("one", "/items/{id}"), {"id": "../../admin?x=1#y"})
    assert seen[0].host == "airflow.example.com"
    assert seen[0].raw_path == b"/items/..%2F..%2Fadmin%3Fx%3D1%23y"


def test_an_answer_over_the_size_limit_is_dropped(tmp_path: Path) -> None:
    held = client(tmp_path, replies(httpx.Response(200, text="x" * 5000)), limits={"response_bytes": 1024})
    with pytest.raises(LimitReached):
        held.read(LIST)


def test_the_request_and_byte_budgets_hold(tmp_path: Path) -> None:
    held = client(tmp_path, replies(httpx.Response(200, json={})), limits={"requests": 2})
    held.read(LIST)
    held.read(LIST)
    with pytest.raises(BudgetSpent, match="2 requests"):
        held.read(LIST)
    wide = client(tmp_path, replies(httpx.Response(200, json=["x" * 2000])), limits={"total_bytes": 1024})
    wide.read(LIST)
    with pytest.raises(BudgetSpent, match="1024 bytes"):
        wide.read(LIST)


def test_retries_wait_longer_each_time_and_then_stop(tmp_path: Path) -> None:
    waited: list[float] = []

    def wait(seconds: float) -> bool:
        waited.append(seconds)
        return False

    session = Session(time.monotonic() + 100, wait=wait, jitter=lambda: 1.0)
    held = client(tmp_path, replies(httpx.Response(503)), session, limits={"retries": 3})
    with pytest.raises(Offline):
        held.read(LIST)
    assert waited == [1.0, 2.0, 4.0] and held.spent.requests == 4 and held.spent.retries == 3


def test_a_wait_beyond_the_deadline_ends_the_read(tmp_path: Path) -> None:
    session = Session(time.monotonic() + 5)
    held = client(tmp_path, replies(httpx.Response(503, headers={"retry-after": "15"})), session)
    began = time.monotonic()
    with pytest.raises(DeadlinePassed):
        held.read(LIST)
    assert time.monotonic() - began < 2


def test_a_passed_deadline_sends_nothing(tmp_path: Path) -> None:
    held = client(tmp_path, replies(httpx.Response(200)), Session(time.monotonic() - 1))
    with pytest.raises(DeadlinePassed):
        held.read(LIST)
    assert held.spent.requests == 0


def test_cancelling_interrupts_a_wait(tmp_path: Path) -> None:
    stop = threading.Event()
    session = Session(time.monotonic() + 60, stop)
    held = client(tmp_path, replies(httpx.Response(503, headers={"retry-after": "19"})), session)
    threading.Timer(0.1, stop.set).start()
    began = time.monotonic()
    with pytest.raises(DeadlinePassed, match="cancelled"):
        held.read(LIST)
    assert time.monotonic() - began < 5


def test_a_low_quota_leaves_the_rest_for_other_users(tmp_path: Path) -> None:
    held = client(tmp_path, replies(httpx.Response(200, json={}, headers={"x-ratelimit-remaining": "49"})))
    held.read(LIST)
    with pytest.raises(QuotaReached, match="fewer than 50"):
        held.read(LIST)
    assert held.spent.requests == 1


def test_a_repeated_page_ends_the_listing(tmp_path: Path) -> None:
    held = client(tmp_path, replies(httpx.Response(200, json={})))
    with pytest.raises(Malformed, match="repeated the same page"):
        list(held.pages(LIST, lambda reply, current: {"page": 1}, params={"page": 1}))


def test_the_breaker_opens_and_later_allows_one_try() -> None:
    now = [0.0]
    breaker = Breaker(2, 60, lambda: now[0])
    breaker.record(False)
    assert breaker.allow()
    breaker.record(False)
    assert not breaker.allow()
    now[0] = 61
    assert breaker.allow() and not breaker.allow()
    breaker.record(True)
    assert breaker.allow() and breaker.allow()


def test_an_open_breaker_spares_the_failing_source(tmp_path: Path) -> None:
    vendor = VENDORS["airflow"]()
    vendor.trouble = lambda request, count: httpx.Response(503)
    given = config(tmp_path, vendor.source, limits={"retries": 0}).model_copy(update={"breaker_failures": 1})
    held = Connectors(given, vendor.transport, lambda seconds: False)
    asked = held.serving("orders", "production")
    held.gather(asked, cutoff())
    before = len(vendor.seen)
    again = held.gather(asked, cutoff())
    assert len(vendor.seen) == before
    assert any("reads are paused" in note for note in again.notes)


def test_one_failing_source_leaves_the_others_whole(tmp_path: Path) -> None:
    broken, fine = VENDORS["airflow"](), VENDORS["pagerduty"]()
    broken.trouble = lambda request, count: httpx.Response(401)
    held = Connectors(config(tmp_path, broken.source, fine.source), together([broken, fine]))
    gathered = held.gather(held.serving("orders", "production"), cutoff())
    assert [s["outcome"] for s in gathered.sources] == ["denied", "ok"]
    assert {r.locator["provider"] for r in gathered.records} == {"pagerduty"}


def test_two_readings_of_the_same_state_are_equal(tmp_path: Path) -> None:
    def once() -> list[Any]:
        vendors = [VENDORS[n]() for n in ("airflow", "bigquery", "github", "dbt")]
        held = Connectors(config(tmp_path, *(v.source for v in vendors)), together(vendors))
        found = held.gather(held.serving("orders", "production"), cutoff())
        return [(r.source_type, r.origin_key, r.fields) for r in found.records]

    assert once() == once()


def test_a_run_that_ends_after_the_alert_is_shown_as_running() -> None:
    row = {
        "started_at": "2026-07-14T02:00:00Z",
        "ended_at": "2026-07-14T04:00:00Z",
        "status": "failed",
        "error": "later",
    }
    seen = as_of(dict(row), cutoff())
    assert seen["status"] == "running"
    assert seen["ended_at"] is None and seen["error"] is None


def written(folder: Path, **changes: Any) -> Path:
    base = VENDORS["airflow"]().source
    return registry_file(folder, {**base, **changes})


@pytest.mark.parametrize(
    "address",
    [
        "http://airflow.example.com",
        "https://10.0.0.4",
        "https://[::1]",
        "https://localhost",
        "https://metadata.google.internal",
        "https://user:pass@airflow.example.com",
        "https://airflow.example.com/../admin",
        "https://airflow.example.com?next=1",
        "https://*.example.com",
    ],
)
def test_an_unapproved_address_is_refused(tmp_path: Path, address: str) -> None:
    with pytest.raises(RegistryError):
        load_registry(written(tmp_path, base_url=address))


@pytest.mark.parametrize(
    "changes",
    [
        {"environment": "unknown"},
        {"project": "../other"},
        {"provider": "sharepoint"},
        {"write": True},
        {"lookback_h": 0},
    ],
)
def test_an_unclear_source_is_refused(tmp_path: Path, changes: dict[str, Any]) -> None:
    with pytest.raises(RegistryError):
        load_registry(written(tmp_path, **changes))


def test_unknown_resources_and_credentials_are_refused(tmp_path: Path) -> None:
    with pytest.raises(RegistryError):
        checked(load_registry(written(tmp_path, resources={"dags": ["orders"], "command": "trigger"})))
    app = {"kind": "github_app", "app_id": "1", "installation_id": 1, "file": str(tmp_path / "token")}
    with pytest.raises(RegistryError, match="does not accept"):
        checked(load_registry(registry_file(tmp_path, VENDORS["airflow"]().source, credential=app)))


def test_a_project_only_reaches_its_own_sources(tmp_path: Path) -> None:
    token = tmp_path / "token"
    first = VENDORS["airflow"]().source
    path = registry_file(tmp_path, first)
    other = registry_file(
        tmp_path, {**first, "name": "airflow-other", "project": "payroll", "environment": "staging"}
    ).read_text()
    registry_file(tmp_path, first)
    path.write_text(path.read_text() + "\n" + other)
    assert token.read_text().strip() == SECRET
    registry = load_registry(path)
    assert registry.projects() == ["orders", "payroll"]
    assert [s.name for s in registry.serving("orders", "production")] == ["airflow-prod"]
    assert registry.serving("payroll", "production") == []
    assert registry.serving("nobody", None) == []


def test_two_environments_need_an_alert_that_names_one(tmp_path: Path) -> None:
    first = VENDORS["airflow"]().source
    path = registry_file(tmp_path, first, {**first, "name": "airflow-test", "environment": "staging"})
    registry = load_registry(path)
    with pytest.raises(RegistryError, match="several environments"):
        registry.serving("orders", None)
    assert [s.name for s in registry.serving("orders", "staging")] == ["airflow-test"]


@pytest.mark.parametrize(
    ("provider", "header", "value"),
    [
        ("airflow", "authorization", f"Bearer {SECRET}"),
        ("dbt", "authorization", f"Token {SECRET}"),
        ("gitlab", "private-token", SECRET),
        ("pagerduty", "authorization", f"Token token={SECRET}"),
    ],
)
def test_each_provider_gets_its_token_form(tmp_path: Path, provider: str, header: str, value: str) -> None:
    with httpx.Client() as http:
        assert Credentials(source(tmp_path, provider), http).headers()[header] == value


def key_pair() -> str:
    return RSAKey.generate_key(2048).as_pem(private=True).decode()


def test_a_google_key_is_exchanged_for_a_read_only_token(tmp_path: Path) -> None:
    key = tmp_path / "key.json"
    key.write_text(
        json.dumps({"client_email": "reader@example.iam.gserviceaccount.com", "private_key": key_pair()})
    )
    sent = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"access_token": "short", "expires_in": 3600})

    held = source(tmp_path, "bigquery", credential={"kind": "google_service_account", "file": str(key)})
    now = [1000.0]
    with httpx.Client(transport=httpx.MockTransport(answer)) as http:
        credentials = Credentials(held, http, lambda: now[0])
        assert credentials.headers()["authorization"] == "Bearer short"
        credentials.headers()
        assert len(sent) == 1
        now[0] += 3600
        credentials.headers()
    assert len(sent) == 2 and sent[0].url.host == "oauth2.googleapis.com"
    assertion = dict(httpx.QueryParams(sent[0].content.decode()))["assertion"]
    middle = assertion.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(middle + "=" * (-len(middle) % 4)))
    assert claims["scope"].endswith("cloud-platform.read-only")


def test_a_github_app_asks_only_for_read_permissions(tmp_path: Path) -> None:
    key = tmp_path / "app.pem"
    key.write_text(key_pair())
    sent = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(201, json={"token": "short"})

    held = source(
        tmp_path,
        "github",
        credential={"kind": "github_app", "app_id": "1", "installation_id": 2, "file": str(key)},
    )
    with httpx.Client(transport=httpx.MockTransport(answer)) as http:
        Credentials(held, http).headers()
    assert set(sent[0]["permissions"].values()) == {"read"}
    assert sent[0]["repositories"] == ["analytics"]


@pytest.mark.parametrize("text", ["", "two\nlines", "naïve"])
def test_an_unusable_credential_is_refused_without_its_value(tmp_path: Path, text: str) -> None:
    held = source(tmp_path)
    (tmp_path / "token").write_text(text)
    with httpx.Client() as http, pytest.raises(Refused) as caught:
        Credentials(held, http).headers()
    assert not text or text not in str(caught.value)


def test_every_provider_has_a_connector_and_an_accepted_credential(tmp_path: Path) -> None:
    assert set(PROVIDERS) == set(ACCEPTED) == set(VENDORS)
    registry = checked(load_registry(ROOT / "config/sources.example.toml"))
    assert {s.provider for s in registry.sources} == set(PROVIDERS)
    assert destinations(registry) == [
        "airflow.example.com",
        "api.github.com",
        "bigquery.googleapis.com",
        "logging.googleapis.com",
        "oauth2.googleapis.com",
    ]


def test_the_command_checks_without_contacting_a_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = str(registry_file(tmp_path, VENDORS["airflow"]().source))
    assert main(["--registry", path, "check"]) == 0
    assert main(["--registry", path, "hosts"]) == 0
    assert main(["--registry", path, "smoke", "--source", "airflow-prod"]) == 2
    said = capsys.readouterr()
    assert "credential file readable" in said.out and "airflow.example.com" in said.out
    assert "needs --authorised" in said.err and SECRET not in said.out + said.err
    (tmp_path / "token").unlink()
    assert main(["--registry", path, "check"]) == 1


def test_the_allowlist_names_whole_hosts_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = str(registry_file(tmp_path, VENDORS["airflow"]().source))
    assert main(["--registry", path, "hosts"]) == 0
    hosts = capsys.readouterr().out.split()
    assert main(["--registry", path, "hosts", "--allowlist"]) == 0
    patterns = capsys.readouterr().out.split()
    assert len(patterns) == len(hosts) > 0
    for host, pattern in zip(hosts, patterns, strict=True):
        assert re.search(pattern, host)
        for other in (f"{host}.evil.test", f"evil-{host}", host.replace(".", "x")):
            assert not re.search(pattern, other)


def test_no_source_is_connected_by_default() -> None:
    held = Connectors(ConnectorsConfig())
    assert held.projects == [] and held.serving("orders", None) == []
