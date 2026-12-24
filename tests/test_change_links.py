from datetime import UTC, datetime

import pytest

from tests.test_change_match import FAILED, change
from tracer.domain.reasoning import ProposedChange
from tracer.gateway.sanitise.pii import mask_free_text_pii
from tracer.ingest.generic import entitlement_action
from tracer.worker.analysis.anomaly import detect
from tracer.worker.analysis.errors import read_error
from tracer.worker.analysis.history import PastIncident, rank
from tracer.worker.analysis.match import match_config, match_entitlement, object_name, withdrawn
from tracer.worker.analysis.patch import binding_back, setting_back
from tracer.worker.analysis.severity import criticality_of, stated_severity
from tracer.worker.stages.specifics import exhausted

ACCOUNT = "exporter@acme.iam.gserviceaccount.com"
DENIED = (
    f"403 Forbidden: {ACCOUNT} does not have storage.objects.create access to the Google Cloud Storage bucket"
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"{DENIED} ledger-archive.", "ledger-archive"),
        ("403 GET https://storage.googleapis.com/ledger-archive: denied", "ledger-archive"),
        ("AccessDenied while writing gs://ledger-archive/2026/part-1", "ledger-archive"),
        (
            "403 User not authorized to perform this action on projects/acme/topics/ledger-archive",
            "ledger-archive",
        ),
        ("Permission denied on secret ledger-archive", "ledger-archive"),
        ("The bucket is not accessible", None),
    ],
)
def test_objects_named_by_a_denial_are_read(text: str, expected: str | None) -> None:
    objects = read_error(text).objects
    assert (objects[0] if objects else None) == expected


@pytest.mark.parametrize(
    "path",
    ["ledger-archive", "gs://ledger-archive/", "projects/_/buckets/ledger-archive", "buckets/ledger-archive"],
)
def test_bucket_paths_name_the_same_bucket(path: str) -> None:
    assert object_name(path) == "ledger-archive"


@pytest.mark.parametrize(
    ("bucket", "action", "supports", "contradicted"),
    [
        ("ledger-archive", "removed", True, []),
        ("ledger-archive", "REMOVE", True, []),
        ("ledger-archive", "ADD", False, ["direction"]),
        ("other-bucket", "removed", False, ["resource"]),
    ],
)
def test_a_bucket_role_removal_is_matched_to_the_denied_bucket(
    bucket: str, action: str, supports: bool, contradicted: list[str]
) -> None:
    removal = change(
        identity=ACCOUNT, permission="roles/storage.objectCreator", resource=bucket, change=action
    )
    match = match_entitlement(
        removal, [], "storage.objects.create", ACCOUNT, FAILED, objects=("ledger-archive",)
    )
    assert match.supports is supports
    assert [d.name for d in match.contradicted] == contradicted


@pytest.mark.parametrize(
    ("word", "expected"),
    [("REMOVE", "removed"), ("role revoked", "removed"), ("binding_removed", "removed"), ("GRANT", "added")],
)
def test_audit_wording_is_read_as_one_action(word: str, expected: str) -> None:
    assert entitlement_action(word) == expected


@pytest.mark.parametrize(
    ("before", "after", "error", "lost"),
    [
        ("443, 5432", "443", "could not connect to server on port 5432", "5432"),
        (["db-a", "db-b"], ["db-a"], "could not resolve host db-b", "db-b"),
        ("443, 5432", "443", "could not connect to server on port 9092", None),
        ("443, 5432", "443", "could not connect to server on port 54321", None),
        ("800", "200", "finished 800 of 900 parts", None),
    ],
)
def test_an_entry_taken_off_a_list_is_tied_to_the_error_that_names_it(
    before: object, after: object, error: str, lost: str | None
) -> None:
    closed = change(target="edge-rules", setting="egress_ports", previous_value=before, new_value=after)
    assert withdrawn(closed, error) == lost


def test_a_closed_port_on_a_shared_network_reaches_the_failing_work() -> None:
    error = "Connection timed out: is the server accepting connections on port 5432?"
    closed = change(target="shared-vpc", setting="egress_ports", previous_value="443, 5432", new_value="443")
    assert match_config(closed, read_error(error).signs, error, {"sync_task"}, FAILED).supports


def test_lowered_capacity_can_explain_a_time_limit() -> None:
    error = "Operation timed out after 2.0 hours"
    lowered = change(target="rollup", setting="reservation_slots", previous_value=800, new_value=200)
    assert match_config(lowered, read_error(error).signs, error, {"rollup"}, FAILED).supports


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("[Errno 28] No space left on device", "disk space"),
        ("java.lang.OutOfMemoryError: Java heap space", "memory"),
        ("CPU limit exceeded for the query", "CPU"),
    ],
)
def test_the_exhausted_resource_is_named(error: str, expected: str) -> None:
    assert exhausted(error) == expected


def test_service_accounts_stay_readable_and_people_do_not() -> None:
    masked, _ = mask_free_text_pii(
        f"{ACCOUNT} was called for meera.iyer@example.com", lambda kind, value: f"[{kind}-1]"
    )
    assert ACCOUNT in masked and "meera.iyer" not in masked


def test_little_history_confirms_only_a_reported_extreme() -> None:
    assert detect([100.0, 101.0, 99.0], 3, 1, reported=True).flagged
    assert not detect([100.0, 101.0, 99.0], 97, 1, reported=True).flagged
    assert not detect([100.0, 101.0, 99.0], 3, 1).flagged


@pytest.mark.parametrize(("word", "level"), [("P1", "S1"), ("sev2", "S2"), ("warning", "S3"), ("??", None)])
def test_stated_severity_words(word: str, level: str | None) -> None:
    found = stated_severity(word)
    assert (found.value if found else None) == level


def test_criticality_words_from_other_catalogues() -> None:
    assert [criticality_of(w) for w in ("Tier 1", "gold", "silver", "minor")] == [
        "critical",
        "critical",
        "standard",
        "noncritical",
    ]


def test_past_incidents_need_more_than_a_shared_word() -> None:
    def past(ident: str, summary: str, failure_class: str) -> PastIncident:
        return PastIncident(ident, summary, failure_class, "2026-01-02T00:00:00Z", "history", f"E-{ident}")

    ranked = rank(
        [
            past("a", "load_ledger ran out of memory after a volume spike", "infra_config"),
            past("b", "marketing page was slow", "other"),
        ],
        {"load_ledger": "component"},
        "infra_config",
        "container killed for exceeding memory limits",
    )
    assert [r["incident_id"] for r in ranked] == ["a"]
    assert "same component load_ledger" in ranked[0]["similarity"]


def test_a_setting_and_a_binding_are_returned_as_a_labelled_diff() -> None:
    setting = setting_back(change(target="svc", setting="pool_size", previous_value=50, new_value=5))
    binding = binding_back(
        change(identity=ACCOUNT, permission="roles/storage.objectCreator", resource="b1", change="removed")
    )
    assert isinstance(setting, ProposedChange) and isinstance(binding, ProposedChange)
    assert "- pool_size: 5" in setting.diff and "+ pool_size: 50" in setting.diff
    assert f"+ member: {ACCOUNT}" in binding.diff
    assert {setting.label, binding.label} == {"PROPOSED, NOT APPLIED"}
    assert datetime(2026, 12, 18, 5, 40, tzinfo=UTC) < FAILED
