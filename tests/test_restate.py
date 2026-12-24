import pytest

from tracer.domain.reasoning import Claim, ClaimKind, ClaimStatus
from tracer.worker.grounding import same_meaning
from tracer.worker.restate import (
    ADDED,
    AMOUNT,
    CAVEAT,
    DENIED,
    LEFT_OUT,
    MOVED,
    OTHER,
    denies,
    quotes_only,
    restated,
    said,
)

NAMES = {
    "ferry_load_manifests": "task",
    "ferry_load_berths": "task",
    "ferry_raw_manifests": "table",
    "quay-gateway": "service",
}
FAILED = "ferry_load_manifests failed for batch 2026-07-03T05:00:00Z"
CAUSE = (
    "tonnage was removed from ferry_raw_manifests, which now has gross_mass. ferry_load_manifests reported:"
    " “no such column: tonnage. Did you mean gross_mass?”. This explains the failure of ferry_load_manifests."
)
RELEASE = "quay-gateway deployed revision q-88 (previously q-87), 9 minutes before the failing run started."
DENIAL = "quay-gateway did not deploy a new revision before the failure."
LIMITED = "The row count fell to 120. It is not known when the fall began."


@pytest.mark.parametrize(
    ("text", "statement"),
    [
        (FAILED, FAILED),
        ("The ferry_load_manifests failed for that batch.", FAILED),
        ("The load manifests task failed for the batch.", FAILED),
        ("ferry_load_manifests has failed for batch 2026-07-03T05:00:00Z.", FAILED),
        (CAUSE, CAUSE),
        ("tonnage was removed from ferry_raw_manifests, which now has gross_mass.", CAUSE),
        (RELEASE.replace("(previously q-87)", "(previously q-87)"), RELEASE),
        (DENIAL, DENIAL),
        ("quay-gateway didn't deploy a new revision before the failure.", DENIAL),
        (LIMITED, LIMITED),
    ],
)
def test_a_faithful_sentence_passes(text: str, statement: str) -> None:
    assert restated(text, [statement], NAMES) is None


@pytest.mark.parametrize(
    ("text", "statement", "reason"),
    [
        ("ferry_load_manifests did not fail for the batch.", FAILED, DENIED),
        ("quay-gateway deployed a new revision before the failure.", DENIAL, DENIED),
        ("The load task failed for the batch.", FAILED, None),
        ("ferry_load_berths failed for the batch.", FAILED, OTHER),
        ("gross_mass was removed from ferry_raw_manifests, which now has tonnage.", CAUSE, MOVED),
        ("This explains the failure of ferry_load_manifests.", CAUSE, LEFT_OUT),
        (RELEASE.replace("9 minutes", "90 minutes"), RELEASE, AMOUNT),
        (RELEASE.replace("9 minutes", "9 hours"), RELEASE, ADDED),
        (RELEASE.replace("before", "after"), RELEASE, ADDED),
        (RELEASE.replace("(previously q-87)", ""), RELEASE, LEFT_OUT),
        ("The row count fell to 120.", LIMITED, CAVEAT),
        ("ferry_load_manifests failed for the batch because quay-gateway was slow.", FAILED, OTHER),
        ("ferry_load_manifests failed twice for the batch.", FAILED, ADDED),
        ("", FAILED, ADDED),
    ],
)
def test_a_changed_sentence_is_stopped_and_the_reason_quotes_nothing(
    text: str, statement: str, reason: str | None
) -> None:
    problem = restated(text, [statement], NAMES)
    assert problem is not None and (reason is None or problem == reason)
    assert not any(name in problem for name in NAMES)


def test_a_consequence_stays_with_the_statement_it_belongs_to() -> None:
    first, _, last = CAUSE.partition(" ferry_load_manifests reported")
    last = "This explains the failure of ferry_load_manifests."
    assert restated(f"{first} {last}", [FAILED, CAUSE], NAMES) is None

    assert restated(f"{first} {FAILED}. {last}", [FAILED, CAUSE], NAMES) == LEFT_OUT


def test_an_unverified_claim_is_told_only_with_its_caveat() -> None:
    claim = Claim(
        claim_id="C3",
        subject="quay-gateway",
        relation="initiated",
        object="failure",
        kind=ClaimKind.inferred,
        supporting_ids=["E1"],
        statement=RELEASE,
        status=ClaimStatus.inferred,
    )
    assert restated(RELEASE, [said(claim)], NAMES) == CAVEAT
    assert restated(said(claim), [said(claim)], NAMES) is None
    settled = claim.model_copy(update={"status": ClaimStatus.established})
    assert said(settled) == RELEASE


def test_a_quotation_has_to_be_the_text_of_the_record_and_its_component() -> None:
    record = '{"error": "no such column: tonnage. Did you mean gross_mass?"}'
    near = {"ferry_load_manifests"}

    def quoted(text: str) -> bool:
        return quotes_only(text, record, NAMES, near)

    assert quoted('ferry_load_manifests reported "no such column: tonnage".')
    assert quoted("The task reported: “no such column: tonnage. Did you mean gross_mass?”")
    assert not quoted('ferry_load_berths reported "no such column: tonnage".')
    assert not quoted('ferry_load_manifests reported "such column: tonnag2".')
    assert not quoted('ferry_load_manifests never reported "no such column: tonnage".')
    assert not quoted('ferry_load_manifests failed because of "no such column: tonnage".')


def test_a_denial_of_an_established_claim_is_recognised_in_any_form() -> None:
    claim = Claim(
        claim_id="C2",
        subject="ferry_load_manifests",
        relation="failed",
        object="failed for batch 2026-07-03T05:00:00Z",
        kind=ClaimKind.observed,
        supporting_ids=["E1"],
        statement=FAILED,
        status=ClaimStatus.established,
    )
    for text in (
        "ferry_load_manifests did not fail for the batch",
        "ferry_load_manifests never failed for the batch.",
        "ferry_load_manifests succeeded for the batch",
        "Why did ferry_load_manifests not fail for the batch?",
        "It is late. ferry_load_manifests didn't fail for the batch.",
    ):
        assert denies(text, [claim], NAMES) == "C2", text
    for text in (
        "ferry_load_berths did not fail for the batch",
        "Why did ferry_load_manifests fail?",
        FAILED,
    ):
        assert denies(text, [claim], NAMES) is None, text


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("On that resource only, bind the role; not on its dataset.", True),
        ("Bind the role not on that resource, only on its dataset.", False),
        ("Bind the role on that resource only, not on its dataset.", True),
        ("Bind the role on that resource, not on its dataset.", False),
    ],
)
def test_a_limit_keeps_what_it_limits(text: str, kept: bool) -> None:
    assert same_meaning(text, "Bind the role on that resource only, not on its dataset.", "") is kept
