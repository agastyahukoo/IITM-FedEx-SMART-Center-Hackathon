import type { ReactNode } from "react";
import { ArrowRight, FileSearch, FlaskConical, ShieldCheck } from "lucide-react";
import type { Brief as BriefData, Pack } from "../api";
import { behindCause } from "./cause";
import { ChallengeThisFix } from "./Challenge";
import { sooner } from "./sooner";
import { pretty, readable } from "./text";

type Cites = (ids: string[]) => ReactNode;

function Confidence({ of, grade, none }: { of: string; grade: string | null; none: string }) {
  const steps = ["Low", "Medium", "High"].indexOf(grade ?? "") + 1;
  return (
    <div>
      <dt>{of} confidence</dt>
      <dd className="level">
        <span className="bars" aria-hidden="true">
          {[1, 2, 3].map((n) => (
            <i key={n} className={n <= steps ? "on" : undefined} />
          ))}
        </span>
        <strong>{grade ?? none}</strong>
      </dd>
    </div>
  );
}

export function Brief({
  pack,
  brief,
  cites,
  show,
  recordOpen = false,
  openProposal,
}: {
  pack: Pack;
  brief: BriefData;
  cites: Cites;
  show: (id: string) => void;
  recordOpen?: boolean;
  openProposal: () => void;
}) {
  const { diagnosis: d, recommendation: r } = pack;
  const change = r.proposed_change;
  const place = change && [change.file ?? change.resource, change.line ? `line ${change.line}` : null].filter(Boolean).join(", ");
  const past = pack.investigation.history_hints?.[0];
  return (
    <section className="overview panel" aria-label="Summary of the incident">
      <div className="why">
        <h2>Why it failed</h2>
        <p className="lead">{readable(brief.cause)}</p>
        <p>{cites(behindCause(d).slice(0, 6))}</p>
      </div>
      <div className="change">
        <h2>
          {brief.proposed ? "Proposed response" : r.withheld_reason ? "Change withheld" : "Assessment"}{" "}
          <span className="tag">Not applied</span>
        </h2>
        <p className="lead">{readable(brief.response)}</p>
        {place && <code>{place}</code>}
        {change && r.rehearsal?.steps.length ? (
          <p className="tried">
            <FlaskConical size={15} aria-hidden="true" /> {readable(r.rehearsal.summary)}
          </p>
        ) : null}
        <div className="actions">
          <button onClick={openProposal}>
            {change ? "See the change and its checks" : "See the risks and checks"} <ArrowRight size={14} />
          </button>
          <ChallengeThisFix pack={pack} cites={cites} recordOpen={recordOpen} closeRecord={() => show("")} />
        </div>
      </div>
      <dl className="wide judge">
        <Confidence of="Cause" grade={brief.cause_confidence} none="Not assessed" />
        <Confidence of="Advice" grade={brief.advice_confidence} none={brief.proposed ? "Not assessed" : "Nothing proposed"} />
        <div>
          <dt>Strongest objection</dt>
          <dd>
            {readable(brief.objection.text)} {cites(brief.objection.evidence_ids)}
          </dd>
        </div>
        <div>
          <dt>{brief.proposed ? "Settle first" : "What is missing"}</dt>
          <dd>
            {brief.blocker ? readable(brief.blocker.text) : "Nothing"} {brief.blocker && cites(brief.blocker.evidence_ids)}
          </dd>
        </div>
      </dl>
      {(brief.decisive || past || pack.prevention) && (
        <div className="wide foot">
          {brief.decisive && (
            <button className="quiet" onClick={() => show(brief.decisive?.evidence_id ?? "")}>
              <FileSearch size={15} /> Open the deciding record: {brief.decisive.text.toLowerCase()} {brief.decisive.evidence_id}
            </button>
          )}
          {pack.prevention && (
            <button className="quiet" onClick={openProposal}>
              <ShieldCheck size={15} /> {sooner(pack.prevention)}
            </button>
          )}
          {past && (
            <span>
              Similar past incident: {past.incident_id}, {past.summary} {past.evidence_id && cites([past.evidence_id])}
            </span>
          )}
        </div>
      )}
    </section>
  );
}

/** Revisions served before the server wrote the summary still open, from the parts they do have. */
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
