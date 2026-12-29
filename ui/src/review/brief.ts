import type { Brief as BriefData, Pack } from "../api";
import { pretty } from "./text";

export function briefFor(pack: Pack): BriefData {
  const { diagnosis: d, recommendation: r, observation: o } = pack;
  if (pack.review.brief) return pack.review.brief;
  const proposed = r.status === "proposed_not_applied";
  const hurt = pack.investigation.impact.find((i) => i.status === "confirmed_affected") ?? pack.investigation.impact[0];
  const gap = d.missing_checks[0] ?? d.open_questions[0];
  return {
    component: o.locations.first_failing_component ?? o.locations.alerting_asset ?? "Component not established",
    consequence: hurt
      ? { text: `${hurt.asset} is ${pretty(hurt.status)}: ${hurt.reason}.`, evidence_ids: hurt.evidence_ids.slice(0, 4) }
      : { text: "No consumer is shown to be affected in the records that were read.", evidence_ids: [] },
    cause: d.root_cause_statement,
    response: r.description || r.phase_note || "No action is proposed.",
    proposed,
    cause_confidence: d.cause_grade,
    advice_confidence: proposed ? r.advice_grade : null,
    objection: { text: gap ?? "Nothing that was read speaks against this conclusion.", evidence_ids: [] },
    blocker: r.withheld_reason || r.prerequisites[0] ? { text: r.withheld_reason ?? r.prerequisites[0] ?? "", evidence_ids: [] } : null,
    decisive: null,
  };
}
