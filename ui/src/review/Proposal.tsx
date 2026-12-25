import type { ReactNode } from "react";
import type { Pack, Premise } from "../api";
import { Diff } from "./Diff";
import { Prevention } from "./Prevention";
import { Rehearsal } from "./Rehearsal";
import { asSentence, pretty, readable } from "./text";

type Cites = (ids: string[]) => ReactNode;
type Advice = Pack["recommendation"];

const STATUS: Record<string, string> = {
  proposed_not_applied: "Proposed, not applied",
  withheld_pending_evidence: "Withheld until more evidence is read",
  none: "No action proposed",
};
const NOW = { hurt: "Hurt by the incident", at_risk: "At risk", healthy: "Healthy now", unknown: "Not known" };

function Points({ title, items }: { title: string; items: string[] | undefined }) {
  if (!items?.length) return null;
  return (
    <>
      <h3>{title}</h3>
      <ul>
        {items.map((s) => (
          <li key={s}>{readable(s)}</li>
        ))}
      </ul>
    </>
  );
}

function Conditions({ decision, cites }: { decision: NonNullable<Advice["decision"]>; cites: Cites }) {
  if (!decision.premises.length) return null;
  const open = decision.premises.filter((p) => p.result !== "supported");
  const held = decision.premises.filter((p) => p.result === "supported");
  const row = (p: Premise) => (
    <div className="line check" key={p.premise_id}>
      <strong>{p.question}</strong>
      <span className={p.result === "supported" ? undefined : "amber"}>
        {p.result === "supported" ? "Holds" : p.stage === "before_proposing" ? "Blocks the proposal" : "Settle before applying"}
      </span>
      <div>
        {asSentence(p.finding)} {p.result !== "supported" && p.needed && <>Needed: {asSentence(p.needed)} </>}
        {cites([...p.evidence_ids, ...p.conflicting_ids])}
      </div>
    </div>
  );
  return (
    <>
      <h3>
        Conditions for this advice{" "}
        <small>
          {held.length} of {decision.premises.length} hold · {decision.playbook}
        </small>
      </h3>
      {open.map(row)}
      {held.length > 0 && (
        <details>
          <summary>
            {held.length} {held.length === 1 ? "condition holds" : "conditions hold"}
          </summary>
          {held.map(row)}
        </details>
      )}
    </>
  );
}

function Checks({ advice, cites }: { advice: Advice; cites: Cites }) {
  return (["before", "after"] as const).map((stage) => {
    const found = (advice.acceptance ?? []).filter((c) => c.stage === stage);
    if (!found.length) return null;
    return (
      <div key={stage}>
        <h3>{stage === "before" ? "Look at before acting" : "Look at after acting"}</h3>
        {found.map((c) => (
          <div className="line check" key={c.question}>
            <strong>{readable(c.question)}</strong>
            <span className={c.known ? undefined : "amber"}>
              <span className="unseen">Expected: </span>
              {readable(c.expected)} {cites(c.evidence_ids)}
            </span>
            <div>
              <span className="otherwise">Otherwise</span> {readable(c.if_not)}
            </div>
          </div>
        ))}
      </div>
    );
  });
}

function Exposure({ advice, impact, cites }: { advice: Advice; impact: Pack["investigation"]["impact"]; cites: Cites }) {
  const x = advice.exposure;
  if (!x)
    return (advice.affected_components ?? []).length ? (
      <>
        <h3>Affected components</h3>
        {(advice.affected_components ?? []).map((c) => (
          <p key={c.name}>
            <strong>{c.name}</strong> · {readable(c.effect)} {cites(c.evidence_ids)}
          </p>
        ))}
      </>
    ) : null;
  const hurt = impact.filter((i) => i.status !== "healthy");
  return (
    <>
      <h3>Hurt by the incident</h3>
      {!hurt.length && <p>No consumer is shown to be affected.</p>}
      {hurt.map((i) => (
        <div className="line" key={i.asset}>
          <strong>{i.asset}</strong>
          <span>{i.status === "confirmed_affected" ? "Affected" : "At risk"}</span>
          <div>
            {readable(i.reason)} {cites(i.evidence_ids.slice(0, 4))}
          </div>
        </div>
      ))}
      <h3>Would receive the change</h3>
      <p>It starts at {x.starts_at.join(", ")} and reaches everything that reads its output, healthy or not.</p>
      {x.assets.map((a) => (
        <div className="line" key={a.name}>
          <strong>
            {a.name} <small>{a.criticality === "unknown" ? a.asset_type : `${a.criticality} ${a.asset_type}`}</small>
          </strong>
          <span>{NOW[a.state]}</span>
          <div>
            {readable(a.effect)} {cites(a.evidence_ids.slice(0, 4))}
          </div>
        </div>
      ))}
      {x.truncated && <p className="warn">{x.reached - x.assets.length} more are not listed.</p>}
      <Points title="Not known about its reach" items={x.unknown} />
    </>
  );
}

export function Proposal({ pack, cites }: { pack: Pack; cites: Cites }) {
  const r = pack.recommendation;
  const proposed = r.status === "proposed_not_applied";
  return (
    <>
      <h2>
        {STATUS[r.status] ?? pretty(r.status)} {r.advice_grade && <small>Advice confidence · {r.advice_grade}</small>}
      </h2>
      {r.withheld_reason && <p className="warn">{asSentence(r.withheld_reason)}</p>}
      <p>
        {readable(r.description)} {cites(r.evidence_ids)}
      </p>
      {r.owner && <p>Owner · {r.owner}</p>}
      {r.proposed_change ? (
        <>
          <Diff change={r.proposed_change} />
          <p>
            Basis · {r.proposed_change.basis} {cites(r.proposed_change.evidence_ids)}
          </p>
        </>
      ) : (
        proposed && r.before_after && <pre>{r.before_after}</pre>
      )}
      {r.rehearsal && <Rehearsal tried={r.rehearsal} cites={cites} />}
      {r.decision && <Conditions decision={r.decision} cites={cites} />}
      <Checks advice={r} cites={cites} />
      <Points title="Prerequisites and assumptions" items={[...r.prerequisites, ...r.assumptions]} />
      <h3>Risks</h3>
      {r.risks.length ? (
        <ul>
          {r.risks.map((s) => (
            <li key={s}>{s}</li>
          ))}
        </ul>
      ) : (
        <p>No risk assessment supplied.</p>
      )}
      <Points title="Validation plan · not executed" items={r.validation} />
      <Points title="Stop conditions" items={r.stop_conditions} />
      <h3>Rollback</h3>
      <p>{r.rollback || "No change proposed."}</p>
      <Exposure advice={r} impact={pack.investigation.impact} cites={cites} />
      {pack.prevention && <Prevention found={pack.prevention} cites={cites} />}
    </>
  );
}
