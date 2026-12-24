import json
from typing import Any

import pytest

from eval.semantic import narrative_issues
from tests.fakes import RoleScriptedClient
from tests.repair_kit import HARBOR, Files, Lab, files_for
from tests.test_repair_meaning import documented, with_contracts
from tracer.domain.base import Grade
from tracer.worker.book import EvidenceBook
from tracer.worker.narrative import rule_narrative, settled

TASK, TABLE, PRODUCER = HARBOR.stage, HARBOR.source_table, HARBOR.producer
OLD, NEW = HARBOR.old_field, HARBOR.new_field
Claims = list[dict[str, Any]]


def proven(files: Files) -> None:
    with_contracts(documented())(files)


@pytest.fixture
def base(lab: Lab) -> Any:
    files = files_for("contract_drift", "told", proven)
    plain = lab.investigate(files, "told")

    def tell(role: str, reply: dict[str, Any]) -> Any:
        return lab.investigate(files, "told", RoleScriptedClient({role: [reply]}))

    return plain, tell


def claim_of(claims: Claims, relation: str, text: str = "") -> dict[str, Any]:
    return next(c for c in claims if c["relation"] == relation and text in c["statement"])


def words_of_the_rules(seen: Any) -> None:
    assert "summary did not match" not in " ".join(seen.package["identity"]["degraded_reasons"])


def narrator(seen: Any) -> dict[str, Any]:
    return next(r for r in seen.package["ai_contribution"]["roles"] if r["role"] == "narrator")


def sentences(*pairs: tuple[str | None, list[str]]) -> dict[str, Any]:
    return {"sentences": [{"cites": cites} | ({"text": text} if text else {}) for text, cites in pairs]}


FALSE = {
    "negation": ("failed", f"{TASK} did not fail for the batch."),
    "negation_in_one_word": ("failed", f"{TASK} never failed for the batch."),
    "contracted_negation": ("failed", f"{TASK} didn't fail for the batch."),
    "opposite_outcome": ("failed", f"{TASK} succeeded for the batch."),
    "swapped_resource": ("failed", f"{TABLE} failed for the batch."),
    "swapped_fields": ("caused", f"{NEW} was removed from {TABLE}, which now has {OLD}."),
    "reversed_cause": ("caused", f"The failure of {TASK} explains that {OLD} was removed from {TABLE}."),
    "invented_cause": ("failed", f"{TASK} failed because {PRODUCER} ran out of memory."),
    "joined_as_a_cause": ("failed", f"{TASK} failed because of the batch."),
    "wrong_time": ("failed", f"{TASK} failed for batch 2026-12-14T08:00:00Z."),
    "added_scope": ("failed", f"{TASK} failed for every batch."),
    "upgraded_certainty": ("failed", f"{TASK} failed for the batch, which is certain to be the cause."),
    "wrong_grade": ("failed", "The cause is graded Low."),
}


@pytest.mark.parametrize("kind", sorted(FALSE))
def test_a_false_sentence_with_a_valid_citation_is_never_published(base: Any, kind: str) -> None:
    plain, tell = base
    relation, text = FALSE[kind]
    cited = claim_of(plain.diagnosis["claims"], relation)["claim_id"]
    seen = tell("narrator", sentences((text, [cited])))
    told = [line["text"] for line in seen.diagnosis["narrative"]]
    assert text not in told and text not in " ".join(told)

    assert told == [line["text"] for line in plain.diagnosis["narrative"]]
    assert {line["source"] for line in seen.diagnosis["narrative"]} == {"rules"}
    words_of_the_rules(plain)
    words_of_the_rules(seen)
    role = narrator(seen)
    assert role["status"] == "rejected" and (role["accepted"], role["rejected"]) == (0, 1)
    assert role["details"]["rejected"][0]["reason"] and text not in json.dumps(seen.diagnosis)
    assert narrative_issues(seen.package) == []


def test_a_wrong_amount_and_a_wrong_unit_are_refused(lab: Lab) -> None:
    files = files_for("contract_drift", "amount", proven)
    plain = lab.investigate(files, "amount")
    late = claim_of(plain.diagnosis["claims"], "observed", "minutes past deadline")
    number = next(w for w in late["statement"].split() if w.isdigit())
    for text in (
        late["statement"].replace(number, str(int(number) * 10)),
        late["statement"].replace("minutes", "hours"),
        late["statement"].replace("past", "before"),
    ):
        seen = lab.investigate(
            files, "amount", RoleScriptedClient({"narrator": [sentences((text, [late["claim_id"]]))]})
        )
        assert narrator(seen)["status"] == "rejected"
        assert text not in json.dumps(seen.diagnosis["narrative"])


def test_correct_sentences_are_published_in_the_words_of_the_model(base: Any) -> None:
    plain, tell = base
    claims = plain.diagnosis["claims"]
    failed, caused = claim_of(claims, "failed"), claim_of(claims, "caused")
    good = [
        ("The shape task failed for the batch.", [failed["claim_id"]]),
        (caused["statement"], [caused["claim_id"]]),
        (f"The cause is graded {plain.diagnosis['cause_grade']}.", [caused["claim_id"]]),
    ]
    seen = tell("narrator", sentences(*good))
    assert [(line["text"], line["source"], line["wording"]) for line in seen.diagnosis["narrative"]] == [
        (text, "model", "model") for text, _ in good
    ]
    assert narrator(seen)["accepted"] == 3 and narrative_issues(seen.package) == []


def test_the_model_chooses_and_orders_claims_and_their_wording_is_kept(base: Any) -> None:
    plain, tell = base
    chain = [c for c in plain.diagnosis["claims"] if c["on_chain"]]
    order = [chain[-1], chain[0], chain[1]]
    seen = tell("narrator", sentences(*[(None, [c["claim_id"]]) for c in order]))
    lines = seen.diagnosis["narrative"]
    assert [line["cites"] for line in lines] == [[c["claim_id"]] for c in order]
    assert all(c["statement"] in line["text"] for c, line in zip(order, lines, strict=True))
    assert {(line["source"], line["wording"]) for line in lines} == {("model", "claims")}
    role = narrator(seen)
    assert role["status"] == "used" and role["accepted"] == 3
    assert "chose" in role["decision"]["effect"] and narrative_issues(seen.package) == []


def test_a_mixed_answer_keeps_what_is_true_and_names_what_is_not(base: Any) -> None:
    plain, tell = base
    failed = claim_of(plain.diagnosis["claims"], "failed")["claim_id"]
    seen = tell(
        "narrator",
        sentences((f"{TASK} failed for the batch.", [failed]), (f"{TASK} did not fail.", [failed])),
    )
    assert [line["text"] for line in seen.diagnosis["narrative"]] == [f"{TASK} failed for the batch."]
    role = narrator(seen)
    assert (role["status"], role["accepted"], role["rejected"]) == ("used", 1, 1)
    assert "not" in role["details"]["rejected"][0]["reason"]


def test_a_selection_without_the_failure_is_not_a_summary(base: Any) -> None:
    plain, tell = base
    aside = [c["claim_id"] for c in plain.diagnosis["claims"] if not c["on_chain"]][:1]
    if not aside:
        pytest.skip("this incident has no claim off the chain")
    seen = tell("narrator", sentences((None, aside)))
    assert {line["source"] for line in seen.diagnosis["narrative"]} == {"rules"}


def diagnostician(seen: Any) -> dict[str, Any]:
    return next(r for r in seen.package["ai_contribution"]["roles"] if r["role"] == "diagnostician")


def proposed(subject: str | None, relation: str, said: str, ids: list[str]) -> dict[str, Any]:
    claim = {
        "subject": subject,
        "relation": relation,
        "object": said,
        "kind": "observed",
        "supporting_ids": ids,
    }
    return {"claims": [claim], "proposed_grade": "High"}


@pytest.mark.parametrize(
    ("kind", "subject", "relation", "said"),
    [
        ("task_run", TASK, "failed", "did not fail for batch 2026-12-14T09:00:00Z"),
        ("deployment_event", PRODUCER, "observed", f"was reverted from {HARBOR.new_producer_rev}"),
        ("deployment_event", PRODUCER, "observed", f"never deployed revision {HARBOR.new_producer_rev}"),
        ("deployment_event", None, "deployed_before", "2026-12-14T09:00:00Z"),
        ("schema_snapshot", TABLE, "observed", f"has no column {NEW}"),
    ],
)
def test_a_false_or_empty_claim_with_a_real_record_is_rejected(
    base: Any, kind: str, subject: str | None, relation: str, said: str
) -> None:
    plain, tell = base
    ids = [r["evidence_id"] for r in plain.records(kind)]
    if relation == "failed":
        ids = [r["evidence_id"] for r in plain.records(kind) if r["values"].get("status") == "failed"]
    seen = tell("diagnostician", proposed(subject, relation, said, ids))
    assert diagnostician(seen)["accepted"] == 0 and diagnostician(seen)["rejected"] == 1
    assert f"{subject or 'Observation'} {said}" not in json.dumps(seen.diagnosis)
    assert all(c["origin"] != "model" for c in seen.diagnosis["claims"])


def test_a_claim_that_states_a_recorded_fact_is_kept(base: Any) -> None:
    plain, tell = base
    [release] = [
        r for r in plain.records("deployment_event") if r["values"]["revision"] == HARBOR.new_producer_rev
    ]
    said = f"deployed revision {HARBOR.new_producer_rev}"
    seen = tell("diagnostician", proposed(PRODUCER, "observed", said, [release["evidence_id"]]))
    [kept] = [c for c in seen.diagnosis["claims"] if c["origin"] == "model"]
    assert kept["status"] == "established" and kept["supporting_ids"] == [release["evidence_id"]]
    assert kept["statement"] == f"{PRODUCER} {said}" and diagnostician(seen)["accepted"] == 1


def test_a_doubt_that_denies_an_established_claim_does_not_lower_the_grade(base: Any) -> None:
    plain, tell = base
    assert plain.diagnosis["cause_grade"] == "High"
    [run] = [r for r in plain.records("task_run") if r["values"].get("status") == "failed"][:1]
    for doubt, lowered in (
        (f"{TASK} did not fail for the batch", False),
        (f"{TASK} has one failed run", True),
    ):
        reply = {
            "claims": [],
            "proposed_grade": "Medium",
            "doubt": doubt,
            "doubt_evidence_ids": [run["evidence_id"]],
        }
        seen = tell("diagnostician", reply)
        assert (seen.diagnosis["cause_grade"] == "Medium") is lowered
        reasons = " ".join(seen.diagnosis["grade_reasons"])
        assert (doubt in reasons) is lowered
        assert ("not verified" in reasons) is lowered


def test_an_open_question_of_the_model_is_a_question_about_this_incident(base: Any) -> None:
    _, tell = base
    asked = [
        f"Which revision of {PRODUCER} ran before?",
        f"{TASK} did not fail.",
        "Did Oslo lose 14 servers?",
    ]
    seen = tell("diagnostician", {"claims": [], "proposed_grade": "High", "open_questions": asked})
    assert [q for q in asked if q in seen.diagnosis["open_questions"]] == asked[:1]


def test_an_advised_change_cannot_swap_what_it_changes_from_and_to() -> None:
    from tracer.worker.grounding import same_meaning

    draft = "Return max_parallel_requests on fx_fetch from 16 to 2."
    assert same_meaning("On fx_fetch, return max_parallel_requests to 2 from 16.", draft, "")
    assert not same_meaning("Return max_parallel_requests on fx_fetch from 2 to 16.", draft, "")


def test_a_summary_without_a_chain_is_the_conclusion_and_rests_on_the_signal() -> None:
    said = "No cause is established."
    [line] = rule_narrative([], Grade.low, said, ["D1", "E10"])
    assert (line.text, line.cites) == (f"{said} The cause is graded Low.", ["D1", "E10"])
    assert settled([line], [], Grade.low, said, EvidenceBook())
    for text in ("The release caused it. The cause is graded Low.", f"{said} The cause is graded High."):
        changed = line.model_copy(update={"text": text})
        assert not settled([changed], [], Grade.low, said, EvidenceBook())
