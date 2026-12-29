import shutil
from pathlib import Path

import pytest

from eval.final.cases import generate
from tests.repair_kit import Lab
from tracer.domain.package import ApprovalPackage
from tracer.worker.stages.prepare import PackageRejected, check_citations


def test_withheld_permission_advice_cites_the_candidate_without_asserting_revocation(
    lab: Lab, tmp_path: Path
) -> None:
    suite = tmp_path / "frozen"
    generate(suite)
    base = tmp_path / "investigation"
    shutil.copytree(suite / "cases" / "f17", base / "bundles" / "f17")
    seen = lab.run_folder(base, "f17")
    candidates = [
        record for record in seen.records("deployment_event") if record["values"].get("kind") == "identity"
    ]
    [candidate] = candidates
    assert candidate["values"]["deploy_id"] in seen.advice["description"]
    assert candidate["evidence_id"] in seen.advice["evidence_ids"]
    assert candidate["evidence_id"] in seen.surfaces["report.md"]
    assert seen.advice["proposed_change"] is None
    assert "revert" not in seen.advice["rollback"].lower()
    assert not any(candidate["evidence_id"] in claim["supporting_ids"] for claim in seen.claims("initiated"))
    assert "denied" in seen.diagnosis["root_cause_statement"].lower()
    package = ApprovalPackage.model_validate(seen.package)
    package.recommendation.evidence_ids.remove(candidate["evidence_id"])
    with pytest.raises(PackageRejected, match="change without its own source"):
        check_citations(package)
