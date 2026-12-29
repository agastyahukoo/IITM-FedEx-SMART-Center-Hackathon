import { ArrowRight } from "lucide-react";
import type { Pack, Premise } from "../api";
import type { CitesFor } from "./cites";
import { responseOf } from "./labels";
import { Block, Line, Points } from "./parts";
import { Prevention } from "./Prevention";
import { Rehearsal } from "./Rehearsal";
import { asSentence, readable } from "./text";

type Advice = Pack["recommendation"];

const NOW = { hurt: "Hurt by the incident", at_risk: "At risk", healthy: "Healthy now", unknown: "Not known" };

function List({ title, items }: { title: string; items: string[] | undefined }) {
  if (!items?.length) return null;
  return (
    <Block title={title}>
      <Points items={items.map(readable)} />
    </Block>
  );
}

function Conditions({ decision, cites }: { decision: NonNullable<Advice["decision"]>; cites: CitesFor }) {
  if (!decision.premises.length) return null;
  const open = decision.premises.filter((p) => p.result !== "supported");
  const held = decision.premises.filter((p) => p.result === "supported");
  const row = (p: Premise) => (
    <Line
      key={p.premise_id}
      name={p.question}
      state={p.result === "supported" ? "Holds" : p.stage === "before_proposing" ? "Blocks the proposal" : "Settle before applying"}
      tone={p.result === "supported" ? "good" : "amber"}
    >
      {asSentence(p.finding)} {p.result !== "supported" && p.needed && <>Needed: {asSentence(p.needed)} </>}
      {cites([...p.evidence_ids, ...p.conflicting_ids])}
    </Line>
  );
  return (
    <Block title="Conditions for this advice" note={`${held.length} of ${decision.premises.length} hold`}>
      {open.map(row)}
      {held.length > 0 && (
        <details>
          <summary>
            {held.length} {held.length === 1 ? "condition holds" : "conditions hold"}
          </summary>
          {held.map(row)}
        </details>
      )}
    </Block>
  );
}

function Checks({ advice, cites }: { advice: Advice; cites: CitesFor }) {
  return (["before", "after"] as const).map((stage) => {
    const found = (advice.acceptance ?? []).filter((c) => c.stage === stage);
    if (!found.length) return null;
    return (
      <Block key={stage} title={stage === "before" ? "Look at before acting" : "Look at after acting"}>
        {found.map((c) => (
          <Line
            key={c.question}
            name={readable(c.question)}
            tone={c.known ? "" : "amber"}
            state={
              <>
                <span className="unseen">Expected: </span>
                {asSentence(c.expected)} {cites(c.evidence_ids)}
              </>
            }
          >
            <span className="faint">Otherwise</span> {readable(c.if_not)}
          </Line>
        ))}
      </Block>
    );
  });
}

function Exposure({ advice, cites }: { advice: Advice; cites: CitesFor }) {
  const x = advice.exposure;
  const affected = advice.affected_components ?? [];
  if (!x)
    return affected.length ? (
      <Block title="Affected components">
        {affected.map((c) => (
          <Line key={c.name} name={c.name}>
            {readable(c.effect)} {cites(c.evidence_ids)}
          </Line>
        ))}
      </Block>
    ) : null;
  return (
    <>
      <Block title="Would receive the change">
        <p>It starts at {x.starts_at.join(", ")} and reaches everything that reads its output, healthy or not.</p>
        {x.assets.map((a) => (
          <Line
            key={a.name}
            state={NOW[a.state]}
            name={
              <>
                {a.name} <small>{a.criticality === "unknown" ? a.asset_type : `${a.criticality} ${a.asset_type}`}</small>
              </>
            }
          >
            {readable(a.effect)} {cites(a.evidence_ids.slice(0, 4))}
          </Line>
        ))}
        {x.truncated && <p className="callout">{x.reached - x.assets.length} more are not listed.</p>}
      </Block>
      <List title="Not known about its reach" items={x.unknown} />
    </>
  );
}

export function Proposal({ pack, cites, go }: { pack: Pack; cites: CitesFor; go: (section: "code") => void }) {
  const r = pack.recommendation;
  const response = responseOf(r);
  const change = r.proposed_change;
  return (
    <>
      <Block title={response.title} note={<span className={`tag ${response.tone}`}>{response.state}</span>}>
        <p className="lead">
          {readable(r.description)} {cites(r.evidence_ids)}
        </p>
        {r.withheld_reason && <p className="callout">{asSentence(r.withheld_reason)}</p>}
        <dl className="facts">
          <div>
            <dt>Owner</dt>
            <dd>{r.owner ?? "Not stated in the records"}</dd>
          </div>
          <div>
            <dt>Advice confidence</dt>
            <dd>{r.advice_grade ?? "Not assessed"}</dd>
          </div>
        </dl>
        {change ? (
          <>
            <p className="muted">
              Basis: {asSentence(change.basis)} {cites(change.evidence_ids)}
            </p>
            <div className="actions">
              <button className="btn small" onClick={() => go("code")}>
                See the change in the code <ArrowRight size={14} aria-hidden="true" />
              </button>
            </div>
          </>
        ) : (
          r.status === "proposed_not_applied" && r.before_after && <pre>{r.before_after}</pre>
        )}
      </Block>
      {r.rehearsal && <Rehearsal tried={r.rehearsal} cites={cites} />}
      {r.decision && <Conditions decision={r.decision} cites={cites} />}
      <Checks advice={r} cites={cites} />
      <div className="pair">
        <Block title="Risks">{r.risks.length ? <Points items={r.risks} /> : <p>No risk assessment supplied.</p>}</Block>
        <List title="Stop conditions" items={r.stop_conditions} />
        <Block title="Rollback">
          <p>{r.rollback || "No change proposed."}</p>
        </Block>
        <List title="Validation plan · not executed" items={r.validation} />
        <List title="Prerequisites and assumptions" items={[...r.prerequisites, ...r.assumptions]} />
      </div>
      <Exposure advice={r} cites={cites} />
      {pack.prevention && <Prevention found={pack.prevention} cites={cites} />}
    </>
  );
}
