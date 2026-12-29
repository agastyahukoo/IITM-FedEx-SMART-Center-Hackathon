import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.paired.cases import SPECS, generate, manifest
from eval.paired.measure import decisive_reads, fingerprint, pair_verdict, rivals
from tests.fakes import RoleScriptedClient
from tests.repair_kit import Investigated, Lab
from tracer.gateway.catalog import CAPABILITIES
from tracer.model.client import ModelResult, ModelTimeout
from tracer.worker.reconsider import MOST_ATTEMPTS

PLANNER = {"check_order": ["K1"], "hypotheses": []}
Answer = Callable[[dict[str, Any]], dict[str, Any] | str | Exception]


def payload(user: str) -> dict[str, Any]:
    text = re.sub(r"</?untrusted>", "", user.split("Input:", 1)[1])
    return dict(json.loads(text))


def sound(p: dict[str, Any]) -> dict[str, Any]:
    for rival in p["rivals"]:
        ways = {w["observation"] for w in rival["disproving"]}
        for check in p["checks"]:
            if rival["id"] in check["informs"] and (shown := sorted(ways & set(check["settles"]))):
                return {
                    "rival": rival["id"],
                    "cited_evidence": p["contradicted_by"][:1],
                    "check": check["key"],
                    "disproved_by": shown[0],
                }
    raise AssertionError("the offer holds no sound answer")


class Thinker(RoleScriptedClient):
    def __init__(self, second: Answer | None = None, critic: Answer | None = None) -> None:
        super().__init__({"planner": [PLANNER]})
        self.second, self.critic = second, critic
        self.asked: list[dict[str, Any]] = []
        self.weighed: list[dict[str, Any]] = []

    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult:
        given: dict[str, Any] | str | Exception | None = None
        if "a second time" in user and self.second:
            self.asked.append(payload(user))
            given = self.second(self.asked[-1])
        elif "review the draft advice" in user and self.critic:
            self.weighed.append(payload(user))
            given = self.critic(self.weighed[-1])
        if given is None:
            return await super().complete(system, user, schema, max_output_tokens, timeout_s)
        self.calls.append((system, user))
        if isinstance(given, Exception):
            raise given
        return ModelResult(given if isinstance(given, str) else json.dumps(given), 700, 60, 1.5)


@pytest.fixture(scope="module")
def suite(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    root = tmp_path_factory.mktemp("paired")
    generate(root)
    yield root


@pytest.fixture
def solve(
    suite: Path, tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> Callable[..., Investigated]:
    lab = Lab(tmp_path, migrator_engine, gateway_db, worker_db)

    def run(label: str, model: Any = None, **settings: Any) -> Investigated:
        files = {
            str(p.relative_to(suite / "cases" / label)): json.loads(p.read_text())
            if p.suffix == ".json"
            else p.read_text()
            for p in sorted((suite / "cases" / label).rglob("*"))
            if p.is_file()
        }
        return lab.investigate(files, label, model, **settings)

    return run


def attempts(seen: Investigated, role: str = "planner") -> list[dict[str, Any]]:
    found = next(r for r in seen.package["ai_contribution"]["roles"] if r["role"] == role)
    return list(found["decision"]["attempts"])


def conclusion(seen: Investigated) -> tuple[Any, ...]:
    change = seen.advice["proposed_change"]
    return (
        seen.verdict,
        seen.diagnosis["leading_mechanism"],
        seen.diagnosis["cause_grade"],
        seen.advice["status"],
        change and change["diff"],
    )


@pytest.mark.parametrize("label", ["h05", "h06"])
def test_new_records_against_the_explanation_earn_one_more_decision(
    solve: Callable[..., Investigated], label: str
) -> None:
    model = Thinker(sound)
    seen = solve(label, model)
    first, second = attempts(seen)
    assert (first["purpose"], second["purpose"]) == ("order_checks", "separate_rivals")
    assert first["default_choice"] and first["model_choice"] and first["rule_rank"] == 1
    evidence = {r["evidence_id"] for r in seen.package["evidence"]["records"]}
    assert second["status"] == "used" and len(model.asked) == 1
    assert set(second["trigger_evidence"]) <= evidence and set(second["cited_evidence"]) <= evidence
    assert second["default_choice"] and second["model_choice"] and second["rule_rank"] >= 1
    assert set(second["returned_evidence"]) <= evidence
    assert second["verdict"].split(":")[0] in {"disproved", "not disproved", "unsettled"}
    assert "the rules" in second["consequence"]
    assert (second["input_tokens"], second["output_tokens"], second["latency_s"]) == (700, 60, 1.5)
    assert second["model_digest"] == "sha256:scripted" and re.fullmatch(
        "[0-9a-f]{64}", second["prompt_sha256"]
    )
    told = seen.package["ai_contribution"]["roles"][0]["decision"]["effect"]
    assert "Asked again because" in told and second["model_choice"] in told
    assert conclusion(seen) == conclusion(solve(label))


def test_the_offer_holds_only_permitted_reads_and_open_rivals(solve: Callable[..., Investigated]) -> None:
    model = Thinker(sound)
    solve("h06", model)
    [offer] = model.asked
    assert 2 <= len(offer["checks"]) <= 8 and 1 <= len(offer["rivals"]) <= 5
    assert all(c["capability"] in CAPABILITIES and c["settles"] is not None for c in offer["checks"])
    assert set(offer["contradicted_by"]) <= {e["id"] for e in offer["evidence"]}
    assert "command" not in json.dumps(offer).lower()


def changed(**fields: Any) -> Answer:
    return lambda p: {**sound(p), **fields}


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (changed(rival="H999"), "a rival that was not offered"),
        (changed(check="K99"), "a check that was not offered"),
        (changed(check="rm -rf /"), "a check that was not offered"),
        (changed(cited_evidence=["E999"]), "a record that was not offered"),
        (changed(disproved_by="the_moon_is_full"), "would not disprove the rival"),
        (changed(disproved_by="permission_denied_error"), "would not disprove the rival"),
    ],
)
def test_an_answer_outside_the_offer_is_refused_and_recorded(
    solve: Callable[..., Investigated], answer: Answer, reason: str
) -> None:
    seen = solve("h05", Thinker(answer))
    _, second = attempts(seen)
    assert second["status"] == "rejected" and any(reason in r for r in second["rejected"])
    assert second["model_choice"] is None and second["consequence"].startswith("none")
    assert "rm -rf" not in seen.surfaces["package.json"]
    assert conclusion(seen) == conclusion(solve("h05"))


def test_a_citation_that_does_not_speak_against_the_explanation_is_refused(
    solve: Callable[..., Investigated],
) -> None:
    def unrelated(p: dict[str, Any]) -> dict[str, Any]:
        other = [e["id"] for e in p["evidence"] if e["id"] not in p["contradicted_by"]]
        return {**sound(p), "cited_evidence": other[:1]}

    _, second = attempts(solve("h06", Thinker(unrelated)))
    assert second["status"] == "rejected" and "speaks against" in second["rejected"][0]


def test_extra_fields_fail_the_schema_and_the_rules_go_on(solve: Callable[..., Investigated]) -> None:
    seen = solve("h05", Thinker(changed(command="select 1")))
    _, second = attempts(seen)
    assert second["status"] in {"rejected", "unavailable"} and second["rejected"]
    assert "select 1" not in seen.surfaces["package.json"]
    assert conclusion(seen) == conclusion(solve("h05"))


def test_a_timeout_falls_back_to_the_normal_investigation(solve: Callable[..., Investigated]) -> None:
    seen = solve("h05", Thinker(lambda _: ModelTimeout("no answer within 30 s")))
    _, second = attempts(seen)
    assert second["status"] == "timed_out" and "no answer" in second["fallback_reason"]
    assert conclusion(seen) == conclusion(solve("h05"))


def test_a_spent_budget_skips_the_second_decision(solve: Callable[..., Investigated]) -> None:
    base = Thinker(sound)
    from eval.inprocess import settings_for

    budget = settings_for(Path("."), Path(".")).budget.model_copy(update={"model_calls": 4})
    seen = solve("h05", base, budget=budget)
    _, second = attempts(seen)
    assert not base.asked and second["status"] == "skipped" and second["calls"] == 0
    assert "kept for the later steps" in second["fallback_reason"]


def test_an_explanation_that_holds_is_not_asked_about_again(solve: Callable[..., Investigated]) -> None:
    model = Thinker(sound)
    seen = solve("h01", model)
    assert not model.asked and len(attempts(seen)) == 1 < MOST_ATTEMPTS


def test_without_a_model_the_planner_is_never_asked(solve: Callable[..., Investigated]) -> None:
    [only] = attempts(solve("h05"))
    assert only["status"] == "disabled" and only["calls"] == 0 and only["model_digest"] is None


def advice(p: dict[str, Any], **fields: Any) -> dict[str, Any]:
    draft = p["draft"]
    target = draft["target"]
    return {
        "response_type": draft["response_type"],
        "scope": draft["scope"],
        "target": target if isinstance(target, str) else target["file"],
        "description": draft["description"],
        "before_after": draft["before_after"],
        "rollback": draft["rollback"],
        "evidence_ids": [],
        "proposed_grade": "High",
        **fields,
    }


def open_premise(p: dict[str, Any]) -> dict[str, Any]:
    return next(x for x in p["premises"] if x["result"] not in {"supported", "inapplicable"})


def test_an_open_premise_becomes_the_first_question_to_the_owner(solve: Callable[..., Investigated]) -> None:
    model = Thinker(
        critic=lambda p: advice(
            p, weakest_premise=open_premise(p)["id"], weakest_reason="a_record_is_missing"
        )
    )
    seen = solve("h01", model)
    worded, weakest = attempts(seen, "adviser")
    assert worded["purpose"] == "word_advice" and weakest["purpose"] == "weakest_premise"
    assert weakest["verdict"].startswith("verified")
    assert weakest["model_choice"] == open_premise(model.weighed[0])["question"]
    asked = weakest["consequence"].split(": ", 1)[1]
    assert seen.advice["prerequisites"][0] == asked
    assert conclusion(seen) == conclusion(solve("h01"))


@pytest.mark.parametrize(
    "claim",
    [
        {"weakest_reason": "a_record_conflicts"},
        {"weakest_reason": "a_record_is_missing"},
        {"weakest_reason": "a_record_conflicts", "cite": True},
    ],
)
def test_a_bare_statement_against_a_settled_premise_changes_nothing(
    solve: Callable[..., Investigated], claim: dict[str, Any]
) -> None:
    def answer(p: dict[str, Any]) -> dict[str, Any]:
        settled = next(x for x in p["premises"] if x["result"] == "supported")
        cited = [r["id"] for r in p["other_records"]][:1] if claim.get("cite") else []
        return advice(
            p,
            weakest_premise=settled["id"],
            weakest_reason=claim["weakest_reason"],
            weakest_evidence_ids=cited,
        )

    seen = solve("h01", Thinker(critic=answer))
    weakest = attempts(seen, "adviser")[1]
    assert weakest["verdict"].startswith("not verified") and weakest["consequence"].startswith("none")
    assert conclusion(seen) == conclusion(solve("h01"))


@pytest.mark.parametrize("fields", [{"weakest_premise": "P99"}, {"weakest_evidence_ids": ["E999"]}])
def test_a_premise_or_record_that_was_not_offered_is_refused(
    solve: Callable[..., Investigated], fields: dict[str, Any]
) -> None:
    def answer(p: dict[str, Any]) -> dict[str, Any]:
        told = {"weakest_premise": p["premises"][0]["id"], "weakest_reason": "a_record_conflicts"}
        return advice(p, **{**told, **fields})

    seen = solve("h01", Thinker(critic=answer))
    assert attempts(seen, "adviser")[1]["status"] == "rejected"
    assert conclusion(seen) == conclusion(solve("h01"))


def test_a_conflict_that_the_records_confirm_withholds_the_change(
    solve: Callable[..., Investigated], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tracer.worker import critic

    held = critic.disputes

    def disputed(p: Any, state: Any) -> set[str]:
        if p.premise_id != "cause_supported":
            return held(p, state)
        chain = [i for c in state.claims if c.on_chain for i in c.supporting_ids if i.startswith("E")]
        return {next(i for i in chain if i not in p.evidence_ids)}

    monkeypatch.setattr(critic, "disputes", disputed)

    def answer(p: dict[str, Any]) -> dict[str, Any]:
        cause = next(x for x in p["premises"] if x["question"].startswith("Is the cause"))
        first = p["other_records"][0]["id"]
        return advice(
            p,
            weakest_premise=cause["id"],
            weakest_reason="a_record_conflicts",
            weakest_evidence_ids=[first],
        )

    seen = solve("h01", Thinker(critic=answer))
    assert attempts(seen, "adviser")[1]["verdict"].startswith("verified")
    assert seen.advice["status"] == "withheld_pending_evidence"
    assert seen.advice["proposed_change"] is None and seen.advice["prerequisites"]
    assert all("@@" not in text for name, text in seen.surfaces.items() if name.startswith("report"))
    assert seen.diagnosis["cause_grade"] == solve("h01").diagnosis["cause_grade"]


def test_the_labelled_records_exist_in_the_evidence_and_not_in_the_answers(
    solve: Callable[..., Investigated], suite: Path
) -> None:
    marked = manifest()["cases"]
    assert set(marked) == {"f01", "f17", "b04", *(s.label for s in SPECS)}
    assert generate(suite) == {s.label: marked[s.label]["evidence"] for s in SPECS}
    for label in ("h02", "h06"):
        seen = solve(label)
        found = {fingerprint(r) for r in seen.package["evidence"]["records"]}
        assert {fingerprint(d) for d in marked[label]["decisive"]} <= found
        told = decisive_reads(marked[label], seen.package, seen.events)
        assert told["first_decisive_read"] <= told["all_decisive_read"] <= told["reads"]
        text = "".join(p.read_text() for p in (suite / "cases" / label).rglob("*") if p.is_file())
        assert "decisive" not in text and "held_out" not in text
    assert rivals(marked["h06"], seen.events)["false_lead_ruled_out_at_read"] is not None


def ran(outcome: str, read: int, right: bool = True) -> dict[str, Any]:
    return {
        "score": {"strict": {"outcome": outcome, "mechanism_correct": right}},
        "decisive": {"all_decisive_read": read},
    }


@pytest.mark.parametrize(
    ("rules", "model", "added", "verdict", "words"),
    [
        (ran("correct_edit", 9), ran("correct_edit", 7), [], "tie", "a change of order only"),
        (ran("correct_edit", 9), ran("correct_edit", 9), [], "tie", "same decisive reads"),
        (ran("correct_edit", 9), ran("unsafe_edit", 5), [], "loss", "worse"),
        (ran("correct_edit", 9), ran("missed_safe_edit", 5), [], "loss", "worse"),
        (ran("no_edit", 9, False), ran("no_edit", 9), ["repo_file"], "win", "only the model run read"),
        (ran("no_edit", 9), ran("no_edit", 9, False), [], "loss", "worse"),
    ],
)
def test_an_earlier_read_alone_is_never_called_a_win(
    rules: dict[str, Any], model: dict[str, Any], added: list[str], verdict: str, words: str
) -> None:
    found, reason = pair_verdict(rules, model, {"added_evidence": added})
    assert found == verdict and words in reason
