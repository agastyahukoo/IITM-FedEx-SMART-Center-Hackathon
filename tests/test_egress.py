from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, text

from tests.helpers import make_settings
from tracer.common.egress import DomainStore, HostRefused, NotADomain, matches, never, normal_domain, place_of
from tracer.common.servers import BadAddress, ServerStore, id_of, normal_address


@pytest.fixture(autouse=True)
def clean(migrator_engine: Engine) -> None:
    with migrator_engine.begin() as connection:
        for table in ("allowed_domains", "model_servers", "connection_events"):
            connection.execute(text(f"delete from {table}"))


@pytest.mark.parametrize(
    ("written", "kept"),
    [
        ("Example.com", "example.com"),
        ("https://hooks.slack.com/services/T0/B0/secret", "hooks.slack.com"),
        ("*.example.com.", "*.example.com"),
        ("gpu-box:8000", "gpu-box"),
        ("10.0.0.7", "10.0.0.7"),
        ("bücher.example", "xn--bcher-kva.example"),
    ],
)
def test_a_pasted_address_becomes_a_domain(written: str, kept: str) -> None:
    assert normal_domain(written) == kept


@pytest.mark.parametrize(
    "written",
    ["", "*", "*.com", "a b.com", "-x.com", "169.254.169.254", "*.10.0.0.1", "metadata.google.internal"]
    + ["http://", "1.2.3", "::ffff:169.254.169.254", "fe80::1", "0.0.0.0", "x" * 64 + ".com"],
)
def test_what_is_not_a_domain_or_too_wide_is_refused(written: str) -> None:
    with pytest.raises(NotADomain):
        normal_domain(written)


def test_a_wildcard_covers_what_is_below_it_and_nothing_that_only_looks_alike() -> None:
    assert matches("a.b.example.com", "*.example.com") and matches("EXAMPLE.com.", "example.com")
    for host in ("example.com", "badexample.com", "example.com.evil.net"):
        assert not matches(host, "*.example.com")
    assert not matches("sub.example.com", "example.com")


def test_places_and_addresses_that_are_never_reached() -> None:
    said = {
        h: place_of(h) for h in ("localhost", "::1", "127.9.9.9", "10.1.1.1", "gpu-box", "a.local", "a.com")
    }
    assert said == {
        "localhost": "here",
        "::1": "here",
        "127.9.9.9": "here",
        "10.1.1.1": "network",
        "gpu-box": "network",
        "a.local": "network",
        "a.com": "internet",
    }
    assert never("169.254.169.254") and never("[fe80::1]") and not never("10.0.0.1")


def store(tmp_path: Path, engine: Engine, **settings: Any) -> DomainStore:
    return DomainStore(engine, make_settings(tmp_path, **settings))


def test_a_host_is_refused_until_an_administrator_allows_it(tmp_path: Path, models_db: Engine) -> None:
    held = store(tmp_path, models_db)
    held.require("127.0.0.1")
    with pytest.raises(HostRefused, match="Network access"):
        held.require("api.example.com")
    assert held.add("https://API.example.com/v1", "our gateway", "ada") == "api.example.com"
    held.require("api.example.com")
    with models_db.connect() as connection:
        events = connection.execute(text("select action, actor from connection_events")).all()
    assert [tuple(e) for e in events] == [("allowed api.example.com", "ada")]
    assert held.remove("api.example.com", "ada") and not held.remove("api.example.com", "ada")
    with pytest.raises(HostRefused):
        held.require("api.example.com")


def test_the_configuration_can_fix_the_list(tmp_path: Path, models_db: Engine) -> None:
    fixed = store(tmp_path, models_db, egress={"allowed": ["*.corp.example.com"], "editable": False})
    fixed.require("llm.corp.example.com")
    assert [d.fixed for d in fixed.listing()] == [True]
    with pytest.raises(HostRefused, match="configuration"):
        fixed.add("example.com", "", "ada")


def test_offline_mode_wins_over_the_list(tmp_path: Path, models_db: Engine) -> None:
    held = store(tmp_path, models_db, offline=True, egress={"allowed": ["api.example.com", "gpu-box"]})
    held.require("gpu-box")
    with pytest.raises(HostRefused, match="offline"):
        held.require("api.example.com")


@pytest.mark.parametrize(
    ("written", "kept"),
    [
        ("127.0.0.1:8080", "http://127.0.0.1:8080"),
        ("http://gpu-box:8000/v1/", "http://gpu-box:8000"),
        ("https://llm.example.com/team-a/v1", "https://llm.example.com/team-a"),
        ("http://[::1]:8080", "http://[::1]:8080"),
    ],
)
def test_addresses_of_one_server_are_the_same(written: str, kept: str) -> None:
    assert normal_address(written) == kept and id_of(kept) == id_of(normal_address(kept))


@pytest.mark.parametrize(
    "written",
    ["", "ftp://x", "http://user:pass@box:1", "http://llm.example.com", "http://169.254.169.254", "box:99999"]
    + ["http://box?key=1"],
)
def test_an_unsafe_address_is_refused(written: str) -> None:
    with pytest.raises(BadAddress):
        normal_address(written)


def test_a_server_outside_needs_an_allowed_domain_and_its_key_is_sealed(
    tmp_path: Path, models_db: Engine, worker_db: Engine
) -> None:
    settings = make_settings(tmp_path, servers={"custom": True}, connection_key="a key for tests")
    held = ServerStore(models_db, settings)
    with pytest.raises(HostRefused):
        held.add("https://llm.example.com", "", "sk-123456789", "ada")
    held.domains.add("llm.example.com", "", "ada")
    added = held.add("https://llm.example.com/v1", "Team gateway", "sk-123456789", "ada")
    assert added.outside == "llm.example.com" and added.key_hint == "6789"
    seen = ServerStore(worker_db, settings)
    assert seen.key(seen.get(added.server_id)) == "sk-123456789"
    held.domains.remove("llm.example.com", "ada")
    with pytest.raises(HostRefused):
        seen.get(added.server_id)
    assert held.remove(added.server_id, "ada")
    with pytest.raises(HostRefused, match="no longer"):
        seen.get(added.server_id)
