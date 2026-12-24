from datetime import UTC, datetime

import pytest

from tracer.domain.evidence import Evidence
from tracer.worker.analysis.match import match_entitlement, operation_dimension, short
from tracer.worker.analysis.resources import parse

FAILED = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)


def change(**values: object) -> Evidence:
    return Evidence(
        evidence_id="E8",
        incident_id="i",
        capability="deploy.get",
        source_type="deployment_event",
        locator={"file": "deployments.json"},
        origin_key="deployments",
        event_time=datetime(2026, 12, 18, 5, 40, tzinfo=UTC),
        retrieval_time=FAILED,
        values=values,
        sha256="0",
    )


REMOVAL = {
    "identity": "loader",
    "permission": "roles/bigquery.dataViewer",
    "resource": "raw_invoices",
    "change": "removed",
}


def test_an_unknown_runtime_identity_leaves_a_matching_removal_unconfirmed() -> None:
    m = match_entitlement(
        change(**REMOVAL), ["example-project:billing.raw_invoices"], "bigquery.tables.getData", None, FAILED
    )
    assert not m.supports and m.candidate
    assert [d.name for d in m.missing] == ["identity"]
    assert {d.name: d.state for d in m.dimensions} == {
        "identity": "unknown",
        "resource": "compatible",
        "operation": "compatible",
        "direction": "compatible",
        "time": "compatible",
        "reversal": "compatible",
    }


def test_a_fully_matching_removal_supports() -> None:
    m = match_entitlement(
        change(**REMOVAL),
        ["example-project:billing.raw_invoices"],
        "bigquery.tables.getData",
        "loader",
        FAILED,
    )
    assert m.supports and not m.missing


def test_a_grant_of_another_service_on_another_resource_is_contradicted() -> None:
    grant = change(
        identity="exporter", permission="roles/storage.objectViewer", resource="archive", change="added"
    )
    m = match_entitlement(grant, ["raw_invoices"], "bigquery.tables.getData", None, FAILED)
    assert not m.supports
    assert {d.name for d in m.contradicted} == {"resource", "operation", "direction"}


def test_another_runtime_identity_or_a_later_change_is_contradicted() -> None:
    other = match_entitlement(change(**REMOVAL), ["raw_invoices"], None, "reporting-reader", FAILED)
    assert [d.name for d in other.contradicted] == ["identity"]
    later = match_entitlement(
        change(**REMOVAL), ["raw_invoices"], None, "loader", datetime(2026, 12, 18, 5, tzinfo=UTC)
    )
    assert [d.name for d in later.contradicted] == ["time"]


def test_missing_data_stays_unknown_and_does_not_support() -> None:
    m = match_entitlement(change(identity="loader"), [], None, None, None)
    assert not m.contradicted and not m.supports


def test_role_to_operation_mapping() -> None:
    assert operation_dimension("roles/bigquery.dataViewer", "bigquery.tables.getData").state == "compatible"
    assert operation_dimension("roles/bigquery.jobUser", "bigquery.tables.getData").state == "contradicted"
    assert operation_dimension("roles/bigquery.custom", "bigquery.tables.getData").state == "unknown"
    assert operation_dimension("tables.getData", "bigquery.tables.getData").state == "compatible"
    assert operation_dimension("tables.updateData", "bigquery.tables.getData").state == "contradicted"
    assert short("`proj:ds.SRC_TABLE`") == "src_table"


def test_config_needs_a_mechanism_and_a_cosmetic_setting_is_contradicted() -> None:
    from tracer.worker.analysis.match import match_config

    oom = frozenset({"resource_limit"})
    error = "Out of memory: worker killed (OOM) at the 2Gi limit"
    memory = change(setting="worker_memory_limit", new_value="2Gi", target="chain")
    log = change(setting="log_timestamp_format", new_value="rfc3339", target="chain")
    other = change(setting="retry_backoff", new_value="5s", target="elsewhere")
    assert match_config(memory, oom, error, {"chain"}, FAILED).supports
    cosmetic = match_config(log, oom, error, {"chain"}, FAILED)
    assert [d.name for d in cosmetic.contradicted] == ["mechanism"] and not cosmetic.supports
    unknown = match_config(other, oom, error, {"chain"}, FAILED)
    assert not unknown.contradicted and not unknown.supports
    host = change(setting="source_host", new_value="files.store.internal")
    assert match_config(
        host, frozenset({"connection"}), "getaddrinfo ENOTFOUND files.store.internal", set(), FAILED
    ).supports


def test_incidents_must_match_region_and_time() -> None:
    from tracer.worker.analysis.match import location_dimension, match_incident

    asia = change(region="asia-south1", service="producer")
    assert not match_incident(asia, "eu", {"producer"}, None, FAILED).supports
    eu = change(region="eu", service="producer")
    assert match_incident(eu, "eu", set(), None, FAILED).supports
    ended = match_incident(eu, "eu", set(), datetime(2026, 12, 18, 5, 50, tzinfo=UTC), FAILED)
    assert [d.name for d in ended.contradicted] == ["time"]
    assert location_dimension("europe-west1", "eu").state == "compatible"
    assert location_dimension("europe-west1", "europe-west4").state == "contradicted"
    assert location_dimension("global", "us-east1").state == "compatible"
    assert location_dimension(None, "eu").state == "unknown"


DENIED = ["example-project:billing.raw_invoices"]
OP = "bigquery.tables.getData"


def removal(**overrides: object) -> Evidence:
    return change(**(REMOVAL | overrides))


@pytest.mark.parametrize(
    ("resource", "gap"),
    [
        ("example-project:payroll.raw_invoices", "dataset payroll is not billing"),
        ("other-project:billing.raw_invoices", "project other-project is not example-project"),
        ("other-project.billing.raw_invoices", "project other-project is not example-project"),
        (
            "projects/other-project/datasets/billing/tables/raw_invoices",
            "project other-project is not example-project",
        ),
    ],
)
def test_the_same_table_name_in_another_dataset_or_project_is_contradicted(resource: str, gap: str) -> None:
    m = match_entitlement(removal(resource=resource), DENIED, OP, "loader", FAILED)
    assert not m.supports and m.state("resource") == "contradicted"
    assert gap in next(d.reason for d in m.dimensions if d.name == "resource")


@pytest.mark.parametrize(
    "resource",
    [
        "example-project:billing.raw_invoices",
        "example-project.billing.raw_invoices",
        "`example-project.billing.raw_invoices`",
        "projects/example-project/datasets/billing/tables/raw_invoices",
        "bq://example-project:billing.raw_invoices",
    ],
)
def test_equivalent_qualified_forms_bind(resource: str) -> None:
    assert match_entitlement(removal(resource=resource), DENIED, OP, "loader", FAILED).supports


def test_a_parent_scope_binds_only_when_it_contains_the_denied_table() -> None:
    dataset = removal(resource="example-project:billing", scope="dataset")
    assert match_entitlement(dataset, DENIED, OP, "loader", FAILED).supports
    other = removal(resource="example-project:payroll", scope="dataset")
    assert match_entitlement(other, DENIED, OP, "loader", FAILED).state("resource") == "contradicted"


def test_a_short_name_resolves_only_from_unique_context() -> None:
    resource = parse(DENIED[0])
    assert resource is not None
    unique = match_entitlement(removal(), DENIED, OP, "loader", FAILED, (resource,))
    assert unique.supports
    two = tuple(r for r in (parse(DENIED[0]), parse("example-project:payroll.raw_invoices")) if r)
    ambiguous = match_entitlement(removal(), DENIED, OP, "loader", FAILED, two)
    assert ambiguous.state("resource") == "unknown" and not ambiguous.supports
    assert "could be any of" in next(d.reason for d in ambiguous.dimensions if d.name == "resource")


def test_an_unverified_role_or_an_edit_never_supports_a_restoration() -> None:
    role = match_entitlement(
        removal(permission="roles/bigquery.unverifiedCustomRole"), DENIED, OP, "loader", FAILED
    )
    assert role.state("operation") == "unknown" and not role.supports and role.candidate
    edit = match_entitlement(removal(change="edited"), DENIED, OP, "loader", FAILED)
    assert edit.state("direction") == "unknown" and not edit.supports and edit.candidate


def test_a_mismatched_principal_is_not_the_runtime_identity() -> None:
    other = match_entitlement(
        removal(identity="loader@other.iam.gserviceaccount.com"),
        DENIED,
        OP,
        "loader@example-project.iam.gserviceaccount.com",
        FAILED,
    )
    assert other.state("identity") == "contradicted"
    partial = match_entitlement(
        removal(identity="loader"), DENIED, OP, "loader@example-project.iam.gserviceaccount.com", FAILED
    )
    assert partial.state("identity") == "unknown" and not partial.supports
    prefixed = match_entitlement(removal(identity="serviceAccount:loader"), DENIED, OP, "loader", FAILED)
    assert prefixed.supports


def test_a_later_regrant_before_the_failure_undoes_the_removal_in_any_record_order() -> None:
    gone = removal(resource=DENIED[0])
    back = Evidence(
        **(
            gone.model_dump()
            | {
                "evidence_id": "E9",
                "event_time": datetime(2026, 12, 18, 5, 50, tzinfo=UTC),
                "values": REMOVAL | {"resource": DENIED[0], "change": "added", "deploy_id": "d-2"},
            }
        )
    )
    for others in ((gone, back), (back, gone)):
        m = match_entitlement(gone, DENIED, OP, "loader", FAILED, (), others)
        assert m.state("reversal") == "contradicted" and not m.supports
        assert "d-2" in next(d.reason for d in m.dimensions if d.name == "reversal")
    after = Evidence(**(back.model_dump() | {"event_time": datetime(2026, 12, 18, 6, 30, tzinfo=UTC)}))
    assert match_entitlement(gone, DENIED, OP, "loader", FAILED, (), (after, gone)).supports
