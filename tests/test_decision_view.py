import json
import re
from collections.abc import Callable
from copy import deepcopy
from html import unescape
from typing import Any

import pytest

from tests.repair_kit import HARBOR, Files, Lab
from tests.test_challenge_this_fix import documented, memory_lowered
from tracer.domain.decision import brief_of, subject_of, with_subject
from tracer.domain.package import ReviewSection
from tracer.exports.render import render_html, render_markdown

SIBLING, SIBLING_BOARD = "harbor_load_fees", "harbor-fee-board"


def with_sibling(files: Files) -> None:
    """Another step of the same pipeline is healthy, and a critical report reads it."""
    memory_lowered(files)
    runs = files["pipeline_runs.json"]["runs"]
    good = [r for r in runs if r["task"] == HARBOR.stage]
    runs += [
        {**r, "task": SIBLING, "status": "success", "error": None, "warehouse_job_id": None} for r in good
    ]
    edge = files["lineage.json"]["edges"][-1]
    files["lineage.json"]["edges"].append({**edge, "from": SIBLING, "to": SIBLING_BOARD})
    board = files["catalog.json"]["assets"][0]
    files["catalog.json"]["assets"].append({**board, "name": SIBLING_BOARD, "policy_id": None})


def test_a_shared_setting_exposes_the_healthy_step_that_uses_it(lab: Lab) -> None:
    seen = lab.investigate(documented("shared", change=with_sibling), "shared")
    reach = seen.advice["exposure"]
    assert (reach["target"], set(reach["starts_at"])) == (
        "worker_memory",
        {HARBOR.stage, HARBOR.publish, SIBLING},
    )
    found = {a["name"]: a for a in reach["assets"]}
    assert found[SIBLING]["state"] == "healthy" and found[HARBOR.stage]["state"] == "hurt"
    assert SIBLING not in {i["asset"] for i in seen.package["investigation"]["impact"]}
    ranks = [a["criticality"] for a in reach["assets"]]
    assert ranks.index("critical") == 0 and ranks == sorted(
        ranks, key=["critical", "unknown", "standard"].index
    )
    assert reach["reached"] >= len(reach["assets"])


def test_checks_state_values_from_records_and_say_when_none_is_known(lab: Lab) -> None:
    seen = lab.investigate(documented("setting", change=memory_lowered), "setting")
    checks = {c["question"]: c for c in seen.advice["acceptance"]}
    now = checks[f"What is worker_memory on {HARBOR.pipeline} now?"]
    later = checks[f"What is worker_memory on {HARBOR.pipeline} after the change?"]
    assert (now["stage"], now["expected"]) == ("before", "3Gi")
    assert later["stage"] == "after" and later["expected"].startswith("12Gi, the value in effect when run ")
    known = {r["evidence_id"] for r in seen.package["evidence"]["records"]}
    for check in checks.values():
        assert check["if_not"] and set(check["evidence_ids"]) <= known
        assert check["known"] or check["expected"].startswith("No record that was read states it")


def test_a_rename_is_checked_against_its_contract_and_its_grain(lab: Lab) -> None:
    def grouped(files: Files) -> None:
        path = next(k for k in files if k.startswith("repo/"))
        files[path] = files[path].replace("select * from cleaned", "select distinct * from cleaned")

    plain = lab.investigate(documented("plain"), "plain").advice["acceptance"]
    assert any(c["expected"].startswith("integer, USD cents, no nulls, as contract") for c in plain)
    assert any("one output row for each source row" in c["expected"] for c in plain)
    fewer = lab.investigate(documented("grouped", change=grouped), "grouped").advice["acceptance"]
    assert not any("one output row for each source row" in c["expected"] for c in fewer)


def withheld(files: Files) -> None:
    files["contracts.json"]["contracts"][-1]["fields"][0]["unit"] = "major units"


@pytest.mark.parametrize(
    ("change", "kind", "label"),
    [(None, "recommendation", "Approve recommendation"), (withheld, "assessment", "Accept assessment")],
)
def test_every_surface_states_the_same_decision(
    lab: Lab, change: Callable[[Files], None] | None, kind: str, label: str
) -> None:
    package = lab.investigate(documented("subject", change=change), "subject").package
    subject, brief = subject_of(package), brief_of(package)
    assert (subject["kind"], subject["approve_label"]) == (kind, label)
    assert subject["fingerprint"] == package["fingerprint"]
    ReviewSection.model_validate(with_subject(package, package["review"]))
    page, words = unescape(render_html(package)), render_markdown(package)
    for shown in (
        subject["text"],
        brief["component"],
        brief["consequence"]["text"],
        brief["cause"],
        brief["objection"]["text"],
        brief["blocker"]["text"],
        brief["decisive"]["evidence_id"],
        f"/api/v1/runs/{package['identity']['run_id']}/trace",
        f"/api/v1/runs/{package['identity']['run_id']}/usage",
    ):
        assert shown in page and shown in words, shown
    assert f'href="#{brief["decisive"]["evidence_id"]}"' in page
    assert page.index("Strongest objection") < page.index("<figure") if kind == "recommendation" else True
    known = {e["evidence_id"] for e in package["evidence"]["records"]}
    known |= {d["derivation_id"] for d in package["evidence"]["derivations"]}
    assert set(brief["objection"]["evidence_ids"]) | set(brief["blocker"]["evidence_ids"]) <= known


def test_the_comparison_is_exported_as_hypothetical_and_never_as_the_decision(lab: Lab) -> None:
    package = lab.investigate(documented("exported"), "exported").package
    page, words = unescape(render_html(package)), render_markdown(package)
    for text in (page, words):
        assert "hypothetical, not a result" in text
        for scenario in package["challenge"]["scenarios"]:
            assert scenario["explanation"] in text and scenario["excluded"]["label"] in text
    broken = deepcopy(package)
    broken["challenge"] = {
        **broken["challenge"],
        "status": "unavailable",
        "reason": "the time limit was reached",
        "scenarios": [],
    }
    assert "Not available: the time limit was reached" in render_markdown(broken)
    assert "Not available: the time limit was reached" in unescape(render_html(broken))


def test_approval_is_not_called_a_resolution(lab: Lab) -> None:
    package = lab.investigate(documented("approved"), "approved").package
    approved = {
        **package["review"],
        "decision_state": "approved",
        "reviewer_reference": "rita",
        "decided_at": "2026-12-14T10:00:00Z",
    }
    review = with_subject(package, approved)
    assert review["outcome"] == "Recommendation approved"
    assert "does not confirm that the incident is resolved" in review["resolution"]
    assert review["resolution"] in unescape(render_html(package, approved))
    rejected = with_subject(package, {**approved, "decision_state": "rejected"})
    assert rejected["outcome"] == "Recommendation rejected" and not rejected.get("resolution")


def test_a_hostile_value_stays_text_in_the_new_sections(lab: Lab) -> None:
    package = json.loads(json.dumps(lab.investigate(documented("hostile"), "hostile").package))
    bad = "<img src=x onerror=alert(1)>"
    package["recommendation"]["acceptance"][0]["expected"] = bad
    package["recommendation"]["exposure"]["assets"][0]["name"] = bad
    package["challenge"]["scenarios"][0]["excluded"]["label"] = bad
    page = render_html(package)
    assert bad not in page and page.count("&lt;img src=x") >= 3


def test_a_package_from_before_these_sections_still_opens(lab: Lab) -> None:
    package: dict[str, Any] = json.loads(json.dumps(lab.investigate(documented("older"), "older").package))
    for name in ("exposure", "acceptance", "decision"):
        package["recommendation"].pop(name)
    package.pop("challenge")
    for name in ("subject", "outcome", "brief", "resolution"):
        package["review"].pop(name, None)
    page, words = render_html(package), render_markdown(package)
    assert "Approve" not in words and re.search(r"decision on the proposed code change", words)
    assert "Strongest objection" in page
