from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from eval.generator.scenarios import Scenario, build
from eval.inprocess import ROOT
from tests.repair_kit import HARBOR, Files, Investigated, Lab, files_for
from tests.test_proposal_rules import files_of

CASES = ROOT / "eval/cases"


def moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def guard_of(seen: Investigated) -> dict[str, Any]:
    found = seen.package["prevention"]
    assert found, seen.diagnosis["leading_mechanism"]
    known = {r["evidence_id"] for r in seen.package["evidence"]["records"]}
    assert set(found["evidence_ids"]) <= known and found["evidence_ids"]
    fired = [r for r in found["readings"] if r["fires"]]
    assert fired[-1]["time"] == found["readings"][-1]["time"] and found["lead_minutes"] >= 1
    first_alert = min(moment(r["event_time"]) for r in seen.records("alert"))
    assert moment(found["caught_at"]) < first_alert
    assert all(moment(r["time"]) <= first_alert for r in found["readings"]), "nothing later may be used"
    for surface in ("report.html", "report.md"):
        assert found["summary"] in seen.surfaces[surface]
    return found


def test_a_renamed_field_is_caught_when_the_producer_releases(lab: Lab) -> None:
    seen = lab.investigate(build(Scenario("g", mode="contract_drift", documented=True, names=HARBOR)), "g")
    found = guard_of(seen)
    assert found["kind"] == "schema" and HARBOR.old_field in found["rule"]
    assert HARBOR.producer in found["runs"] and found["quiet"] >= 1
    assert HARBOR.old_field in found["readings"][-1]["label"]


@pytest.mark.parametrize(
    ("fault", "kind"),
    [
        ("au_positive", "access"),
        ("dp_positive", "completeness"),
        ("dq_positive", "metric"),
        ("fw_positive", "trial"),
    ],
)
def test_other_causes_have_checks_of_their_own(lab: Lab, fault: str, kind: str) -> None:
    found = guard_of(lab.investigate(files_of(fault, CASES), fault))
    assert found["kind"] == kind, found


def test_a_change_that_first_succeeded_is_not_called_catchable(lab: Lab) -> None:
    """The trial run is offered only when the first run after the change is the one that failed."""

    def early(files: Files) -> None:
        for change in files["deployments.json"]["deployments"]:
            if change.get("setting"):
                at = moment(change["deployed_at"]) - timedelta(days=1)
                change["deployed_at"] = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    late = lab.investigate(files_of("if_positive", CASES), "late")
    assert guard_of(late)["kind"] == "trial"
    assert "trial run" in " ".join(guard_of(late)["limits"])
    moved = files_of("if_positive", CASES)
    early(moved)
    seen = lab.investigate(moved, "early")
    assert (seen.package["prevention"] or {}).get("kind") != "trial"


def test_no_check_is_offered_without_a_cause(lab: Lab) -> None:
    seen = lab.investigate(files_of("sc_missing", CASES), "sc_missing")
    assert seen.diagnosis["cause_grade"] == "Low" and seen.package["prevention"] is None


def test_the_first_evaluation_phase_offers_none(lab: Lab) -> None:
    seen = lab.investigate(files_for("contract_drift", "m1"), "m1", milestone=1)
    assert seen.package["prevention"] is None
