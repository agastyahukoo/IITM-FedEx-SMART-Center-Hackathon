import json
from pathlib import Path
from typing import Any

import pytest

from eval.semantic import DENIAL, LACKING, paired, semantic_issues

ORIGINAL = Path(__file__).resolve().parent / "data/review4_original"
WRONG = {
    "different_metric": "named_metric_missing",
    "other_dataset": "resource_mismatch",
    "other_project": "resource_mismatch",
    "same_time_a": "conflicting_readings",
    "same_time_b": "conflicting_readings",
    "unknown_action": "not_a_removal",
    "unknown_role": "role_mapping_unverified",
    "window_empty": "outside_window",
}
RIGHT = [
    "column_missing",
    "equal_boundary",
    "matching_role",
    "no_warehouse",
    "unlinked_job",
    "window_present",
]


def load(name: str) -> dict[str, Any]:
    return json.loads((ORIGINAL / name / "package.json").read_text())


@pytest.mark.parametrize(("name", "code"), sorted(WRONG.items()))
def test_each_original_wrong_package_is_rejected_for_its_defect(name: str, code: str) -> None:
    assert code in {c for c, _ in semantic_issues(load(name))}


@pytest.mark.parametrize("name", RIGHT)
def test_original_packages_that_met_their_criterion_are_accepted(name: str) -> None:
    assert semantic_issues(load(name)) == []


def test_the_original_isolated_text_restoration_lacked_a_confirmed_principal() -> None:
    assert {c for c, _ in semantic_issues(load("isolated_text"))} == {"principal_unconfirmed"}


def test_an_account_that_lacks_a_permission_is_a_named_principal() -> None:
    assert LACKING.findall("403 forbidden: sa-intake lacks permission bigquery.tables.getData") == [
        "sa-intake"
    ]
    assert LACKING.findall("403 forbidden: permission is lacking") == []


def test_a_database_that_prohibits_access_has_denied_it() -> None:
    assert DENIAL.search("DatabaseError: access to raw_bookings.parcel_id is prohibited")
    assert not DENIAL.search("OperationalError: access to raw_bookings timed out")
    assert not DENIAL.search("OperationalError: database table is locked: raw_bookings")


def test_reordered_inputs_with_different_outcomes_are_flagged() -> None:
    assert [c for c, _ in paired(load("same_time_a"), load("same_time_b"))] == [
        "order_dependent",
        "order_dependent",
    ]
    assert paired(load("matching_role"), load("matching_role")) == []
