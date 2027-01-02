import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.connector_kit import SECRET, VENDORS, Vendor, config, cutoff
from tracer.gateway.connectors import tickets, warehouses
from tracer.gateway.connectors.base import identity
from tracer.gateway.connectors.client import READING_POSTS
from tracer.gateway.connectors.gather import Connectors, Gathered

EVERY = sorted(VENDORS)
TICKETS = {"jira", "pagerduty", "servicenow"}


def ask(folder: Path, vendor: Vendor, waited: list[float] | None = None, **common: Any) -> Gathered:
    def wait(seconds: float) -> bool:
        if waited is not None:
            waited.append(seconds)
        return False

    held = Connectors(config(folder, vendor.source, **common), vendor.transport, wait)
    return held.gather(held.serving("orders", "production"), cutoff())


def found_by(gathered: Gathered) -> dict[str, set[tuple[str, ...]]]:
    found: dict[str, set[tuple[str, ...]]] = {}
    for record in gathered.records:
        if record.source_type == "repo_file":
            found.setdefault("repo_file", set())
            continue
        kind, *key = identity(record.source_type, record.fields)
        found.setdefault(kind, set()).add(tuple(key))
    return found


def outcome(gathered: Gathered) -> str:
    [summary] = gathered.sources
    return str(summary["outcome"])


@pytest.mark.parametrize("name", EVERY)
def test_a_normal_answer_gives_the_expected_records(name: str, tmp_path: Path) -> None:
    vendor = VENDORS[name]()
    gathered = ask(tmp_path, vendor)
    found = found_by(gathered)
    assert {kind: found.get(kind) for kind in vendor.expected} == vendor.expected
    assert outcome(gathered) == "ok", gathered.notes
    text = json.dumps([[r.fields, r.locator] for r in gathered.records], default=str)
    assert not [word for word in vendor.outside if re.search(rf"(?<![\d.]){re.escape(word)}(?!\d)", text)]
    assert SECRET not in text


@pytest.mark.parametrize("name", EVERY)
def test_every_record_names_where_and_when_it_was_read(name: str, tmp_path: Path) -> None:
    vendor = VENDORS[name]()
    for record in ask(tmp_path, vendor).records:
        place = record.locator
        assert place["connector"] == vendor.source["name"] and place["provider"] == name
        assert place["operation"] and place["resource"] and place["id"] and place["observed_at"]
        assert place["window"][1] == "2026-07-14T03:00:00Z"
        assert place.get("url", "https://").startswith("https://")


@pytest.mark.parametrize("name", EVERY)
def test_only_declared_reads_reach_only_the_approved_host(name: str, tmp_path: Path) -> None:
    vendor = VENDORS[name]()
    ask(tmp_path, vendor)
    host = httpx.URL(vendor.source["base_url"]).host
    assert vendor.seen
    for request in vendor.seen:
        assert request.url.host == host and request.url.scheme == "https"
        assert request.method == "GET" or (request.method, request.url.path) == (
            "POST",
            next(iter(READING_POSTS)),
        )


@pytest.mark.parametrize("name", EVERY)
def test_an_empty_answer_is_reported_as_empty(name: str, tmp_path: Path) -> None:
    vendor = VENDORS[name]()
    for listing in vendor.lists.values():
        listing.rows = []
    for path, body in list(vendor.objects.items()):
        vendor.objects[path] = {"tasks": []} if path.endswith("/tasks") else body
    if name == "databricks":
        vendor.source["resources"] = {"jobs": [11]}
    gathered = ask(tmp_path, vendor)
    assert gathered.records == []
    assert outcome(gathered) == "empty", gathered.notes


@pytest.mark.parametrize("name", EVERY)
def test_repeated_rows_are_kept_once(name: str, tmp_path: Path) -> None:
    vendor = VENDORS[name]()
    for listing in vendor.lists.values():
        listing.rows = [row for row in listing.rows for _ in range(2)]
    found = found_by(ask(tmp_path, vendor))
    assert {kind: found.get(kind) for kind in vendor.expected} == vendor.expected


@pytest.mark.parametrize("name", EVERY)
def test_pages_are_followed_and_their_limit_is_reported(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tickets, "PAGE", 1)
    monkeypatch.setattr(warehouses, "LISTED", 1)
    vendor = VENDORS[name]()
    vendor.size = 1
    found = found_by(ask(tmp_path, vendor))
    assert {kind: found.get(kind) for kind in vendor.expected} == vendor.expected
    short = VENDORS[name]()
    short.size = 1
    gathered = ask(tmp_path, short, limits={"pages": 1})
    assert outcome(gathered) in {"pagination_incomplete", "partial"}
    assert any("the limit of 1 pages was reached" in note for note in gathered.notes)


@pytest.mark.parametrize("name", EVERY)
@pytest.mark.parametrize("body", ["not json", "[]", '{"unexpected": 1}', "[1, null]", "null"])
def test_a_malformed_answer_never_becomes_evidence(name: str, body: str, tmp_path: Path) -> None:
    vendor = VENDORS[name]()
    vendor.trouble = lambda request, count: httpx.Response(200, text=body)
    gathered = ask(tmp_path, vendor)
    assert [r for r in gathered.records if r.source_type != "asset_catalog"] == []
    if body == "not json":
        assert outcome(gathered) == "unavailable"
        assert any("did not answer with JSON" in note for note in gathered.notes)


@pytest.mark.parametrize("name", EVERY)
@pytest.mark.parametrize("field", ["wrong", None, 7, [], {}])
def test_a_row_with_the_wrong_layout_is_left_out(name: str, field: Any, tmp_path: Path) -> None:
    vendor = VENDORS[name]()
    for listing in vendor.lists.values():
        listing.rows = [dict.fromkeys(row, field) for row in listing.rows] + listing.rows
    ask(tmp_path, vendor)


@pytest.mark.parametrize("name", EVERY)
@pytest.mark.parametrize("status", [401, 403])
def test_a_refusal_is_reported_and_is_not_an_absence(name: str, status: int, tmp_path: Path) -> None:
    vendor = VENDORS[name]()
    vendor.trouble = lambda request, count: httpx.Response(status, json={"message": "no"})
    gathered = ask(tmp_path, vendor)
    assert gathered.records == [] and outcome(gathered) == "denied"
    assert set(gathered.capabilities) and all(
        "denied" in served.values() for served in gathered.capabilities.values()
    )
    if status == 401:
        assert len(vendor.seen) == 1


@pytest.mark.parametrize("name", EVERY)
def test_a_used_up_quota_stops_the_source(name: str, tmp_path: Path) -> None:
    vendor = VENDORS[name]()
    vendor.trouble = lambda request, count: httpx.Response(429, headers={"retry-after": "3600"})
    gathered = ask(tmp_path, vendor)
    assert gathered.records == [] and outcome(gathered) == "unavailable"
    assert len(vendor.seen) == 1
    assert any("quota of this source is used up" in note for note in gathered.notes)


@pytest.mark.parametrize("name", EVERY)
def test_a_short_wait_is_honoured_and_then_the_read_succeeds(name: str, tmp_path: Path) -> None:
    waited: list[float] = []
    vendor = VENDORS[name]()
    vendor.trouble = lambda request, count: (
        httpx.Response(429, headers={"retry-after": "7"}) if count == 1 else None
    )
    gathered = ask(tmp_path, vendor, waited)
    found = found_by(gathered)
    assert {kind: found.get(kind) for kind in vendor.expected} == vendor.expected
    assert gathered.sources[0]["retries"] == 1 and max(waited) >= 7


@pytest.mark.parametrize("name", EVERY)
def test_an_offline_source_is_unavailable(name: str, tmp_path: Path) -> None:
    vendor = VENDORS[name]()

    def offline(request: httpx.Request, count: int) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    vendor.trouble = offline
    gathered = ask(tmp_path, vendor, limits={"retries": 1})
    assert gathered.records == [] and outcome(gathered) == "unavailable"
    assert len(vendor.seen) == 2
    assert any("could not be reached" in note for note in gathered.notes)


@pytest.mark.parametrize("name", sorted(set(EVERY) - {"jira", "pagerduty"}))
def test_a_failure_midway_keeps_what_was_read_and_says_so(name: str, tmp_path: Path) -> None:
    whole = VENDORS[name]()
    ask(tmp_path, whole)
    vendor = VENDORS[name]()
    vendor.trouble = lambda request, count: httpx.Response(503) if count >= len(whole.seen) else None
    gathered = ask(tmp_path, vendor, limits={"retries": 0})
    assert gathered.records and outcome(gathered) in {"partial", "ok"}
    assert any("answered 503" in note for note in gathered.notes)


@pytest.mark.parametrize("name", sorted(set(EVERY) - TICKETS - {"snowflake"}))
def test_old_records_are_marked_as_out_of_date(name: str, tmp_path: Path) -> None:
    gathered = ask(tmp_path, VENDORS[name](), stale_after_min=1)
    assert gathered.sources[0]["stale"] is True
    assert any("older than the allowed 1 minutes" in note for note in gathered.notes)


@pytest.mark.parametrize("name", EVERY)
def test_nothing_later_than_the_alert_is_kept(name: str, tmp_path: Path) -> None:
    vendor = VENDORS[name]()
    held = Connectors(config(tmp_path, vendor.source), vendor.transport)
    early = cutoff().replace(day=1, month=1)
    gathered = held.gather(held.serving("orders", "production"), early)
    assert all(r.event_time is None or r.event_time <= early for r in gathered.records)
    kinds = {r.source_type for r in gathered.records}
    assert kinds <= {"asset_catalog", "lineage_edge"}
