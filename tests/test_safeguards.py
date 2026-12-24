import copy
import json
from pathlib import Path
from typing import Any

import pytest
from markupsafe import escape
from sqlalchemy import Engine

from eval.export_check import APPENDIX, disagreements
from eval.validate import proposal_is_complete, severity_is_justified
from tests.test_worker_e2e import run_case
from tracer.exports.render import render_html

NOWHERE = Path()


@pytest.mark.parametrize(
    ("name", "kind", "terms"),
    [
        ("golden_documented", "code_change", ("USD cents", "key", "null rate", "rev-zfm-77")),
        ("if_positive", "config_change", ("worker_memory_limit",)),
        ("au_positive", "permission_review", ("intended",)),
        ("dq_positive", "data_reconciliation", ("values are right",)),
        ("ap_positive", "wait_and_recheck", ("next batch is due",)),
        ("gc_positive", "escalation", ("hv-2210",)),
        ("fw_positive", "escalation", ("version this advice starts from",)),
        ("a3_refresh_failed", "escalation", ("zephyr_refresh_dashboard",)),
    ],
)
async def test_every_kind_of_proposal_says_when_to_stop(
    name: str,
    kind: str,
    terms: tuple[str, ...],
    tmp_path: Path,
    migrator_engine: Engine,
    gateway_db: Engine,
    worker_db: Engine,
) -> None:
    package, _ = await run_case(tmp_path, name, migrator_engine, gateway_db, worker_db)
    rec = package["recommendation"]
    assert (rec["status"], rec["response_type"]) == ("proposed_not_applied", kind)
    assert proposal_is_complete(NOWHERE, package) == []
    stops = " ".join(rec["stop_conditions"])
    assert all(term in stops for term in terms), rec["stop_conditions"]

    failed, *others = rec["affected_components"]
    assert failed["name"] == package["observation"]["locations"]["first_failing_component"]
    assert all(c["evidence_ids"] for c in others)
    hurt = {i["asset"] for i in package["investigation"]["impact"] if i["status"] != "healthy"}
    assert hurt <= {c["name"] for c in rec["affected_components"]}

    if kind == "wait_and_recheck" or name == "gc_positive":
        assert "Revert" not in rec["rollback"] and "stale" in rec["rollback"]


@pytest.mark.parametrize("name", ["golden", "unfamiliar_mechanism", "a6_self_healed"])
async def test_advice_without_a_change_promises_none_of_it(
    name: str, tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    package, _ = await run_case(tmp_path, name, migrator_engine, gateway_db, worker_db)
    rec = package["recommendation"]
    assert rec["status"] != "proposed_not_applied" and rec["proposed_change"] is None
    assert rec["stop_conditions"] == [] and rec["affected_components"] == []
    assert proposal_is_complete(NOWHERE, package) == []


async def test_the_checker_finds_each_part_that_is_missing(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    package, _ = await run_case(tmp_path, "golden_documented", migrator_engine, gateway_db, worker_db)

    def without(field: str, value: Any) -> list[str]:
        changed = json.loads(json.dumps(package))
        changed["recommendation"][field] = value
        return proposal_is_complete(NOWHERE, changed)

    assert proposal_is_complete(NOWHERE, copy.deepcopy(package)) == []
    for field in ("affected_components", "risks", "prerequisites", "validation", "stop_conditions"):
        assert any(field.replace("_", " ") in p for p in without(field, [])), field
    assert without("rollback", " ")
    assert without("stop_conditions", ["The job succeeded."])
    assert without("validation", ["The totals were compared and match."])
    assert without(
        "affected_components", [{"name": "nobody_knows_me", "effect": "x", "evidence_ids": ["E1"]}]
    )


async def test_the_page_has_to_show_what_the_package_says(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    package, _ = await run_case(tmp_path, "golden_documented", migrator_engine, gateway_db, worker_db)
    page = render_html(package)
    assert disagreements(package, page) == []
    [appendix] = APPENDIX.findall(page)
    assert json.dumps(package["review"]["decision_state"]).strip('"') in appendix
    shown = page.replace(appendix, "[appendix]")
    advice, found = package["recommendation"], package["diagnosis"]
    parts = {
        "verdict": package["observation"]["verdict"],
        "severity reasons": package["observation"]["severity"]["factors"][0]["finding"],
        "chronology": package["investigation"]["timeline"][0]["label"],
        "causal link": found["causal_links"][0]["statement"],
        "summary": found["narrative"][0]["text"],
        "cause grade": found["cause_grade"],
        "proposed diff": advice["proposed_change"]["diff"].splitlines()[-1].strip(),
        "affected component": advice["affected_components"][1]["name"],
        "prerequisites": advice["prerequisites"][0],
        "risks": advice["risks"][0],
        "validation": advice["validation"][0],
        "stop conditions": advice["stop_conditions"][0],
        "rollback": advice["rollback"],
        "review state": package["review"]["decision_state"],
    }
    for name, said in parts.items():
        without = shown.replace(str(escape(said)), "…")
        assert without != shown, name
        cut = without.replace("[appendix]", appendix)
        assert any(name in problem for problem in disagreements(package, cut)), name
    first = found["causal_links"][0]["supporting_ids"][0]
    unlinked = page.replace(f'href="#{first}"', 'href="#gone"')
    assert any(f"{first} supports a causal link" in p for p in disagreements(package, unlinked))


async def test_a_package_of_an_earlier_release_is_reported_and_not_a_crash(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    package, _ = await run_case(tmp_path, "golden_documented", migrator_engine, gateway_db, worker_db)
    assert severity_is_justified(NOWHERE, package) == []
    del package["observation"]["severity"]["factors"]
    assert severity_is_justified(NOWHERE, package) == ["0 severity factors instead of 6"]
