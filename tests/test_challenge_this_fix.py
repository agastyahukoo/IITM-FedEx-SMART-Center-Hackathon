import json
import random
import string
from collections.abc import Callable
from copy import deepcopy
from typing import Any

import pytest

from eval.generator.scenarios import Names, Scenario, build
from tests.repair_kit import HARBOR, Files, Investigated, Lab
from tracer.domain.challenge import Challenge
from tracer.domain.package import ApprovalPackage
from tracer.exports.render import render_html, render_markdown
from tracer.worker import challenge as challenged
from tracer.worker.stages import prepare

RANKS = ["Low", "Medium", "High"]


def invented(seed: int) -> Names:
    """Names that no rule could know, with the old and new field unrelated to each other."""
    rng = random.Random(seed)

    def word(n: int = 6) -> str:
        return "".join(rng.choice(string.ascii_lowercase) for _ in range(n))

    a, b = word(), word(5)
    return Names(
        dashboard=f"{a}-{b}",
        extract=f"{a}-{word()}",
        stage=f"{a}_{word()}",
        publish=f"{b}_{word()}",
        refresh=f"{a}_{word()}_{b}",
        pipeline=f"{word()}_{a}",
        source_table=f"{word()}_{b}",
        producer=f"{word()}-{a}",
        repo=f"{word()}-{b}",
        sql_path=f"{word(4)}/{word()}.sql",
        old_field=f"{word(4)}_{word(3)}",
        new_field=f"{word(4)}_{word(3)}",
        reader_rev=f"{rng.randrange(16**8):08x}",
        new_producer_rev=f"{rng.randint(5, 9)}.{rng.randint(0, 9)}",
        old_producer_rev=f"{rng.randint(1, 4)}.{rng.randint(0, 9)}",
        job_prefix=word(4),
        project=word(),
        unrelated=f"{word()}-{word()}",
        identity=f"{word()}-{word()}",
        owner=f"team-{word()}",
        consumer_owner=f"team-{word()}",
    )


def documented(label: str, names: Names = HARBOR, change: Callable[[Files], None] | None = None) -> Files:
    files = build(Scenario(label, mode="contract_drift", documented=True, names=names))
    if change:
        change(files)
    return files


def shuffled(seed: int) -> Callable[[Files], None]:
    def change(files: Files) -> None:
        for payload in files.values():
            for rows in payload.values() if isinstance(payload, dict) else []:
                if isinstance(rows, list):
                    random.Random(seed).shuffle(rows)

    return change


def by_role(seen: Investigated) -> dict[str, dict[str, Any]]:
    found = seen.package["challenge"]
    assert found["status"] == "available", found["reason"]
    assert (found["source_reads"], found["model_calls"]) == (0, 0)
    for s in found["scenarios"]:
        assert RANKS.index(s["cause_grade"]) <= RANKS.index(seen.diagnosis["cause_grade"])
        assert not set(s["remaining_ids"]) & set(s["excluded"]["evidence_ids"])
        assert s["explanation"].count(". ") <= 2 and s["explanation"].startswith("Without the ")
        assert s["proposal"] != "withheld" or s["request"]
    return {s["role"]: s for s in found["scenarios"]}


@pytest.mark.parametrize("seed", [3, 11, 29])
def test_the_change_falls_with_its_contract_and_the_cause_does_not(lab: Lab, seed: int) -> None:
    names = invented(seed)
    seen = lab.investigate(documented("sources", names, shuffled(seed)), "sources")
    assert seen.advice["status"] == "proposed_not_applied" and seen.diagnosis["cause_grade"] == "High"
    found = by_role(seen)

    contract = found["change_proof"]
    [record] = [seen.record(i) for i in contract["excluded"]["evidence_ids"]]
    assert record["source_type"] == "data_contract"
    assert names.new_field in {f["name"] for f in record["values"]["fields"]}
    assert (contract["diagnosis"], contract["cause_grade"]) == ("cause_supported", "High")
    assert contract["proposal"] == "withheld" and names.source_table in contract["request"]
    changed = {c["premise_id"]: (c["before"], c["after"]) for c in contract["changed_premises"]}
    assert changed["replacement_documented"] == ("supported", "unknown")
    assert not contract["lost_statements"] and contract["remaining_ids"]

    reader = found["diagnosis_proof"]
    assert {seen.record(i)["source_type"] for i in reader["excluded"]["evidence_ids"]} == {"repo_file"}
    assert reader["diagnosis"] == "cause_needs_evidence" and reader["proposal"] == "withheld"
    assert names.sql_path in reader["request"] and reader["lost_statements"] and reader["kept_statements"]

    control = found["control"]
    assert (control["proposal"], control["diagnosis"]) == ("still_supported", "cause_supported")
    assert control["reason_codes"] == ["nothing_changed"] and not control["changed_premises"]
    cited = {i for c in seen.diagnosis["claims"] for i in c["supporting_ids"]}
    cited |= {i for p in seen.advice["decision"]["premises"] for i in p["evidence_ids"]}
    assert not cited & set(control["excluded"]["evidence_ids"])


def second_contract(**changes: Any) -> Callable[[Files], None]:
    """Another record of the replacement, either from someone else or the same one exported again."""

    def change(files: Files) -> None:
        contracts = files["contracts.json"]["contracts"]
        contracts.append({**deepcopy(contracts[-1]), "contract_id": "agreement-second", **changes})

    return change


def test_a_second_independent_contract_keeps_the_change_standing(lab: Lab) -> None:
    note = "Agreed with the finance consumers."
    seen = lab.investigate(
        documented("two", change=second_contract(migration_note=note, version="f-9")), "two"
    )
    left_out = by_role(seen)["change_proof"]
    contracts = {r["evidence_id"] for r in seen.records("data_contract")}
    assert len(left_out["excluded"]["evidence_ids"]) == 1
    assert (left_out["proposal"], left_out["diagnosis"]) == ("still_supported", "cause_supported")
    assert contracts & set(left_out["remaining_ids"])


def test_the_same_contract_exported_twice_is_one_source(lab: Lab) -> None:
    seen = lab.investigate(documented("copy", change=second_contract()), "copy")
    left_out = by_role(seen)["change_proof"]
    assert len(left_out["excluded"]["evidence_ids"]) == 2 == len(left_out["excluded"]["origins"])
    assert "1 more of the same" in left_out["excluded"]["label"]
    assert (left_out["proposal"], left_out["diagnosis"]) == ("withheld", "cause_supported")


def other_unit(files: Files) -> None:
    files["contracts.json"]["contracts"][-1]["fields"][0]["unit"] = "major units"


def conflicting(files: Files) -> None:
    """A second contract in force at the same time gives the replacement another unit."""
    second_contract(version="q-3")(files)
    files["contracts.json"]["contracts"][-1]["fields"][0]["unit"] = "major units"


@pytest.mark.parametrize("change", [other_unit, conflicting])
def test_a_withheld_change_cannot_be_challenged_back_into_a_proposal(
    lab: Lab, change: Callable[[Files], None]
) -> None:
    seen = lab.investigate(documented("unit", change=change), "unit")
    assert seen.advice["status"] == "withheld_pending_evidence" and seen.advice["prerequisites"]
    assert seen.package["challenge"]["status"] == "unavailable"
    assert "no change is proposed" in seen.package["challenge"]["reason"]
    assert not seen.package["challenge"]["scenarios"]


def memory_lowered(files: Files) -> None:
    for name in ("contracts.json", "schema_snapshots.json", "warehouse_jobs.json"):
        files.pop(name)
    failed = next(r for r in files["pipeline_runs.json"]["runs"] if r["status"] == "failed")
    failed.update({"error": "Out of memory: worker killed at the 3Gi limit", "warehouse_job_id": None})
    files["deployments.json"]["deployments"] = [
        {
            "deploy_id": "cfg-change-7",
            "target": HARBOR.pipeline,
            "kind": "config",
            "revision": "cfg-7",
            "deployed_at": "2026-12-14T08:50:00Z",
            "setting": "worker_memory",
            "previous_value": "12Gi",
            "new_value": "3Gi",
            "summary": "right-size the workers",
        }
    ]


def test_removing_the_only_record_of_the_earlier_value_withdraws_the_exact_reversal(lab: Lab) -> None:
    seen = lab.investigate(documented("setting", change=memory_lowered), "setting")
    change = seen.advice["proposed_change"]
    assert change["operation"] == "restore_setting"
    left_out = by_role(seen)["change_proof"]
    assert left_out["excluded"]["evidence_ids"] == change["evidence_ids"][:1]
    assert left_out["proposal"] == "withheld"
    assert "value_recorded" in {c["premise_id"] for c in left_out["changed_premises"]}
    assert any(HARBOR.stage in s for s in left_out["kept_statements"])


def test_an_unsupported_or_unfinished_comparison_says_why(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    real = challenged.challenge

    def reason(change: Callable[..., Challenge], name: str) -> str:
        monkeypatch.setattr(prepare, "challenge", change)
        seen = lab.investigate(documented(name), name)
        assert seen.advice["status"] == "proposed_not_applied" and seen.verdict == "REAL"
        found = seen.package["challenge"]
        assert found["status"] == "unavailable" and not found["scenarios"]
        return str(found["reason"])

    def broken(*args: Any) -> Challenge:
        raise RuntimeError("secret-looking detail")

    def tampered(state: Any, *args: Any) -> Challenge:
        weaker = {**state.cause, "rule_grade": "Medium"}
        return real(state.model_copy(update={"cause": weaker}), *args)

    assert "time set aside" in reason(lambda *a: real(*a, limit_s=-1), "slow")
    assert reason(broken, "broken") == "the comparison could not be completed"
    assert "does not" not in reason(tampered, "tampered") and "not Medium" in reason(tampered, "again")


def test_the_comparison_leaves_the_official_result_as_it_was(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_it = lab.investigate(documented("same"), "same").package
    monkeypatch.setattr(prepare, "challenge", lambda *a: challenged.unavailable("switched off"))
    without = lab.investigate(documented("same"), "same").package

    def substance(package: dict[str, Any]) -> str:
        kept = {k: package[k] for k in ("observation", "diagnosis", "recommendation")}
        kept["values"] = [(r["evidence_id"], r["values"]) for r in package["evidence"]["records"]]
        kept["reads"] = package["run_declaration"]["source_calls"]
        return json.dumps(kept, sort_keys=True, default=str)

    assert substance(with_it) == substance(without)


def test_the_trace_names_records_only_and_old_packages_still_render(lab: Lab) -> None:
    seen = lab.investigate(documented("trace"), "trace")
    [event] = [e for e in seen.events if e["type"] == "challenge_assessed"]
    body = json.dumps(event["payload"])
    assert event["payload"]["outcome"] == "available"
    assert HARBOR.source_table not in body and HARBOR.new_field not in body

    old = {k: v for k, v in seen.package.items() if k != "challenge"}
    old["observation"] = {
        k: v for k, v in old["observation"].items() if k not in {"other_alerts", "separate_issues"}
    }
    assert ApprovalPackage.model_validate(old).challenge is None
    assert render_html(old) and render_markdown(old)
