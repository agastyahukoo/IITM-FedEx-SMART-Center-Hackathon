from copy import deepcopy

from eval.strict import strict_evidence
from tests.repair_kit import Lab
from tests.test_tracer_review import example


def test_strict_scoring_rejects_a_valid_sql_edit_with_a_changed_value(lab: Lab) -> None:
    package = lab.investigate(example("strict-transformation"), "strict-transformation").package
    assert strict_evidence(package)["edit_issues"] == []
    edited = deepcopy(package)
    change = edited["recommendation"]["proposed_change"]
    assert "net_amount_minor as net_cents" in change["diff"]
    change["diff"] = change["diff"].replace(
        "net_amount_minor as net_cents", "net_amount_minor + 10 as net_cents"
    )
    assert strict_evidence(edited)["edit_issues"]


def test_strict_scoring_rejects_an_initiating_event_cited_to_an_unrelated_record(lab: Lab) -> None:
    seen = lab.investigate(example("strict-causality"), "strict-causality")
    package = deepcopy(seen.package)
    [initiated] = [claim for claim in package["diagnosis"]["claims"] if claim["relation"] == "initiated"]
    initiated["statement"] = "Change chg-90909 removed a required binding."
    assert any("matching change source" in reason for reason in strict_evidence(package)["unsupported"])
