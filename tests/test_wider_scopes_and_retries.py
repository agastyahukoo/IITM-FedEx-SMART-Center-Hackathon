"""Two gaps that the held-out incidents showed: a role taken away above the table, and a retry that wrote twice."""

import pytest

from eval.semantic import bound, scope_ref, table_ref
from tracer.ingest.exports import audit_changes, scope_of
from tracer.ingest.formats import Collected
from tracer.worker.analysis.match import resource_dimension, worded_operation


@pytest.mark.parametrize(
    ("path", "scope"),
    [
        ("projects/north-hub", "project"),
        ("//cloudresourcemanager.googleapis.com/projects/north-hub", "project"),
        ("projects/north-hub/datasets/parcels", "dataset"),
        ("projects/north-hub/datasets/parcels/tables/scans", "table"),
        ("organizations/77", "organization"),
        ("projects/_/buckets/scans-in", None),
        ("", None),
    ],
)
def test_the_audit_log_says_how_much_a_policy_covers(path: str, scope: str | None) -> None:
    assert scope_of(path) == scope


def test_a_role_removed_on_the_project_is_tied_to_a_table_inside_it_only() -> None:
    into = Collected()
    delta = {"action": "REMOVE", "role": "roles/bigquery.dataViewer", "member": "serviceAccount:sorter@x"}
    row = {
        "timestamp": "2026-05-04T03:00:00Z",
        "protoPayload": {
            "resourceName": "projects/north-hub",
            "serviceData": {"policyDelta": {"bindingDeltas": [delta]}},
        },
    }
    assert audit_changes([row], "audit.json", into) == []
    [change] = into.deployments
    assert (change["resource"], change["scope"]) == ("north-hub", "project")

    def state(table: str) -> str:
        return resource_dimension(change["resource"], [table], change["scope"]).state

    assert state("north-hub:parcels.scans") == "compatible"
    assert state("south-hub:parcels.scans") == "contradicted"


def test_a_role_covers_a_denied_read_only_when_it_gives_the_data() -> None:
    assert worded_operation("roles/bigquery.dataEditor", "read").state == "compatible"
    assert worded_operation("roles/bigquery.user", "read").state == "unknown"
    assert worded_operation("roles/storage.objectViewer", "write").state == "unknown"


def test_the_scoring_knows_that_a_project_holds_its_tables() -> None:
    changed = scope_ref("north-hub", "project")
    inside, outside = table_ref("north-hub:parcels.scans"), table_ref("south-hub:parcels.scans")
    assert changed is not None and inside is not None and outside is not None
    assert bound(changed, inside, []) is None
    assert bound(changed, outside, []) is not None
