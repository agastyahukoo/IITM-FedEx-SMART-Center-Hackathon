import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from eval.replay_library import FREIGHT, RECORDED, TARGET, VERIFIED, redefine
from tests.repair_kit import Lab
from tracer.domain.package import ApprovalPackage

INDEX = json.loads((TARGET / "index.json").read_text())


@pytest.mark.parametrize("entry", INDEX["cases"], ids=lambda e: str(e["id"]))
def test_every_kept_case_is_a_readable_package(entry: dict[str, Any]) -> None:
    folder = TARGET / entry["id"]
    package = json.loads((folder / "package.json").read_text())
    ApprovalPackage.model_validate(package)
    for name, digest in entry["sha256"].items():
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == digest
    assert package["review"]["decision_state"] == "awaiting_review"


def test_the_library_tells_the_two_outcomes_apart() -> None:
    kept = {e["id"]: json.loads((TARGET / e["id"] / "package.json").read_text()) for e in INDEX["cases"]}
    same, freight = kept["verified-rename"], kept["freight-conflict"]
    assert same["recommendation"]["proposed_change"]["diff"]
    assert freight["recommendation"]["proposed_change"] is None
    assert "including freight" in freight["recommendation"]["withheld_reason"]
    assert same["diagnosis"]["root_cause_statement"] == freight["diagnosis"]["root_cause_statement"]
    assert kept["unresolved-access"]["recommendation"]["status"] == "withheld_pending_evidence"
    assert kept["recorded-model"]["run_declaration"]["model_name"].startswith("qwen3:4b")
    asked = kept["model-choices"]["ai_contribution"]["roles"][0]["decision"]["attempts"]
    assert asked[0]["model_choice"] and asked[0]["default_choice"]
    assert any(f["kind"] for e in kept["hidden-instruction"]["evidence"]["records"] for f in e["flags"])


def test_the_freight_case_changes_one_definition(tmp_path: Path) -> None:
    copied = tmp_path / "contracts.json"
    shutil.copy(VERIFIED / "contracts.json", copied)
    before = json.loads(copied.read_text())
    redefine(copied)
    after = json.loads(copied.read_text())
    assert after["contracts"][1]["fields"][0].pop("metric_definition") == FREIGHT
    before["contracts"][1]["fields"][0].pop("metric_definition")
    assert before == after


def test_the_kept_outcomes_match_the_code(lab: Lab, tmp_path: Path) -> None:
    kept = {e["id"]: e["status"] for e in INDEX["cases"]}
    for ident, _, source in RECORDED:
        base = tmp_path / ident
        shutil.copytree(source, base / "bundles" / ident)
        if ident == "freight-conflict":
            redefine(base / "bundles" / ident / "contracts.json")
        assert lab.run_folder(base, ident).advice["status"] == kept[ident]
