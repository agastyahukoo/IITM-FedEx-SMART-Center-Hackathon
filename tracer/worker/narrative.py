import json
import re
from typing import Any

from tracer.domain.base import Grade
from tracer.domain.package import AiRole, NarrativeLine, RoleDecision
from tracer.domain.reasoning import Claim
from tracer.model.prompts import trusted
from tracer.model.schemas import NarrativeSentence, NarratorOutput
from tracer.model.structured import attempt_of, call_structured, left_to_rules, model_fallback
from tracer.worker.book import EvidenceBook
from tracer.worker.context import RunContext
from tracer.worker.deps import Deps
from tracer.worker.restate import CITING, FLAGGED, SYSTEM_ID, names_of, quotes_only, restated, said, sentences
from tracer.worker.state import WorkflowState

CERTAIN = re.compile(
    r"(?i)\b(?:certain(?:ly)?|definitely|undoubtedly|without (?:a )?doubt|proven|confirmed|guaranteed|beyond doubt)\b"
)
MAX_SENTENCES = 6


def citable(claims: list[Claim]) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for claim in claims:
        found[claim.claim_id] = set(claim.supporting_ids)
        for ident in claim.supporting_ids:
            found.setdefault(ident, {ident})
    return found


def record_text(book: EvidenceBook, ident: str) -> str:
    record = book.items.get(ident)
    if record is not None:
        return f"{record.excerpt or ''} {json.dumps(record.values, default=str)}"
    derivation = book.derivations.get(ident)
    return json.dumps(derivation.result, default=str) if derivation else ""


def graded(grade: Grade) -> str:
    return f"The cause is graded {grade.value}."


def basis(cites: list[str], claims: list[Claim]) -> list[Claim]:
    named = [c for c in claims if c.claim_id in cites]
    records = {i for i in cites if not i.startswith("C")}
    return named or [c for c in claims if records and records <= set(c.supporting_ids)]


def concluding(claims: list[Claim]) -> list[Claim]:
    chain = [c for c in claims if c.on_chain]
    return [c for c in chain if c.relation in {"caused", "initiated"}] or chain[:3]


def reject_reason(
    sentence: NarrativeSentence, claims: list[Claim], book: EvidenceBook, grade: Grade, statement: str = ""
) -> str | None:
    allowed = citable(claims)
    if not sentence.cites:
        return "no citation"
    if any(c not in allowed for c in sentence.cites):
        known = [c for c in sentence.cites if SYSTEM_ID.fullmatch(c) and c not in allowed]
        return f"cites {', '.join(known) or 'something'}, which no validated claim rests on"
    text = sentence.text.strip()
    if not text:
        return None if basis(sentence.cites, claims) else "cites no claim whose words can be used"
    named = set(SYSTEM_ID.findall(text)) - set(sentence.cites)
    if named:
        return f"names {', '.join(sorted(named))} without citing it"
    if FLAGGED.search(text):
        return "repeats text flagged as untrusted"
    if grade is not Grade.high and CERTAIN.search(text):
        return f"states certainty for a {grade.value} grade"
    sources = {i for c in sentence.cites for i in allowed[c]}
    haystack = " ".join(record_text(book, i) for i in sources)
    for quote in sentence.quotes:
        if not quote.strip() or quote not in haystack:
            return "quote not found in the cited evidence"
        if quote not in text:
            return "listed quote does not appear in the sentence"
    chosen = basis(sentence.cites, claims)
    names = names_of(book, claims)
    plain = CITING.sub("", text)
    if quotes_only(plain, haystack, names, {c.subject for c in chosen if c.subject}):
        return None

    needed = {c.claim_id for c in concluding(claims)}
    whole = [statement] if statement and needed and needed <= {c.claim_id for c in chosen} else []
    problem = restated(plain, [*map(said, chosen), *whole, graded(grade)], names)
    return f"not supported by what it cites: {problem}" if problem else None


def told(lines: list[NarrativeLine], statement: str) -> bool:
    known = " ".join(line.text for line in lines)
    return all(part in known for part in sentences(statement))


def rule_narrative(
    claims: list[Claim], grade: Grade, statement: str, signal: list[str]
) -> list[NarrativeLine]:
    lines = [
        NarrativeLine(text=said(c), cites=[c.claim_id], source="rules")
        for c in claims
        if c.on_chain and c.statement
    ]
    lines = lines[: MAX_SENTENCES - 1]
    lines.append(
        NarrativeLine(
            text=graded(grade) if told(lines, statement) else f"{statement} {graded(grade)}",
            cites=[c.claim_id for c in concluding(claims)] or signal,
            source="rules",
        )
    )
    return lines


def line_of(sentence: NarrativeSentence, claims: list[Claim]) -> NarrativeLine:
    if text := sentence.text.strip():
        return NarrativeLine(text=text, cites=sentence.cites, source="model", wording="model")
    chosen = {c.claim_id: c for c in basis(sentence.cites, claims)}
    order = [i for i in sentence.cites if i in chosen] or list(chosen)[:1]
    ended = [t if t.endswith((".", "!", "?", "”")) else f"{t}." for t in (said(chosen[i]) for i in order)]
    return NarrativeLine(
        text=" ".join(ended) if len(order) > 1 else said(chosen[order[0]]),
        cites=sentence.cites,
        source="model",
    )


async def narrate(
    ctx: RunContext, state: WorkflowState, deps: Deps, statement: str, signal: list[str]
) -> list[NarrativeLine]:
    grade = Grade(state.cause.get("grade", "Low"))
    claims = state.claims
    fallback = rule_narrative(claims, grade, statement, signal)
    if not claims:
        state.ai_roles.append(
            AiRole(role="narrator", status="skipped", summary="no validated claims to summarise")
        )
        return fallback
    if left_to_rules(
        deps.model, ctx.settings.model.use, state, "narrator", "not asked: the rules wrote the summary"
    ):
        return fallback
    payload: dict[str, Any] = {
        "grade": trusted(grade.value),
        "leading_mechanism": trusted(str(state.cause.get("mechanism") or "none")),
        "standing": trusted(str(state.cause.get("standing") or "none")),
        "claims": [
            {
                "id": c.claim_id,
                "statement": said(c),
                "status": None if c.status.value == "established" else trusted(c.status.value),
            }
            for c in claims
        ],
    }
    result = await call_structured(
        deps.model,
        deps.prompts,
        ctx.budget,
        ctx.trace,
        "narrator",
        payload,
        NarratorOutput,
        "How can the validated claims be summarised?",
    )
    if result.value is None:
        model_fallback(state, "narrator", result, "summary built from the validated claims by rules")
        return fallback
    kept: list[NarrativeLine] = []
    rejected: list[dict[str, str]] = []
    for number, sentence in enumerate(result.value.sentences[:MAX_SENTENCES], 1):
        if reason := reject_reason(sentence, claims, ctx.book, grade, statement):
            cites = ", ".join(c for c in sentence.cites if SYSTEM_ID.fullmatch(c))
            rejected.append({"sentence": str(number), "cites": cites, "reason": reason})
            ctx.trace.emit("claim_rejected", detail={"narrative_sentence": number, "reason": reason})
        else:
            kept.append(line_of(sentence, claims))
    chain = {c.claim_id for c in claims if c.on_chain}
    shown = {c.claim_id for line in kept for c in basis(line.cites, claims)}
    if kept and chain and not chain & shown:
        rejected.append({"sentence": "all", "cites": "", "reason": "they leave out the failure itself"})
        kept = []
    chosen = sum(line.wording == "claims" for line in kept)
    state.ai_roles.append(
        AiRole(
            role="narrator",
            status="used" if kept else "rejected",
            summary=f"{len(kept)} sentences kept, {len(rejected)} discarded by the validator"
            + ("" if kept else "; summary built from the validated claims by rules"),
            accepted=len(kept),
            rejected=len(rejected),
            details={"rejected": rejected},
            decision=RoleDecision(
                result_ids=sorted({c for line in kept for c in line.cites}),
                accepted=[line.text[:120] for line in kept],
                rejected=rejected,
                reason="a sentence may only say what the validated claims it cites say",
                effect=f"it chose and ordered {len(kept)} sentences of the summary; {chosen} in the words of the"
                f" claims, {len(kept) - chosen} in its own words"
                if kept
                else "none; the rule summary was kept",
                attempts=[
                    attempt_of(
                        "order_summary",
                        result,
                        rejected=[r["reason"] for r in rejected],
                        consequence=f"{len(kept)} sentences kept"
                        if kept
                        else "none; the rule summary was kept",
                    )
                ],
            ),
        )
    )
    return kept or fallback


def built(line: NarrativeLine) -> NarrativeSentence:
    return NarrativeSentence.model_construct(text=line.text, cites=line.cites, quotes=[])


def settled(
    lines: list[NarrativeLine], claims: list[Claim], grade: Grade, statement: str, book: EvidenceBook
) -> bool:
    conclusion = f"{statement} {graded(grade)}"
    return all(
        reject_reason(built(line), claims, book, grade, statement) is None
        if basis(line.cites, claims)
        else line.text == conclusion
        for line in lines
    )
