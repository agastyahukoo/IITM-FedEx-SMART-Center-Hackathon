import type { Hypothesis, Pack } from "../api";
import type { CitesFor } from "./cites";
import { Block, Line, Points } from "./parts";
import { asSentence, asTitle, moment, pretty } from "./text";
import { Neighbours, Severity, Travelled } from "./Views";

const STANDING = ["supported", "open", "unresolved", "weakened", "rejected"];
const TONES: Record<string, string> = { supported: "good", open: "warn", unresolved: "warn" };
const RELATIONS: Record<string, string> = {
  refined: "Tells the same story in more or less detail as",
  competes: "Competes with",
};

function Explanation({ hypothesis: h, cites }: { hypothesis: Hypothesis; cites: CitesFor }) {
  return (
    <details open={h.status === "supported"}>
      <summary>
        <span>{h.description || asSentence(pretty(h.mechanism))}</span>
        <span className={`tag ${TONES[h.status] ?? ""}`}>{asTitle(h.status)}</span>
      </summary>
      <p>{h.closure_reason ? asSentence(h.closure_reason) : "Still open."}</p>
      {h.related_to && h.relation !== "none" && (
        <p>
          {RELATIONS[h.relation ?? ""] ?? "Would be a separate cause beside"} {cites([h.related_to])}
          {h.separating_check && `. This would separate them: ${h.separating_check}`}
        </p>
      )}
      <dl className="sheet">
        <div>
          <dt>For</dt>
          <dd>{h.evidence_for.length ? cites(h.evidence_for) : "None"}</dd>
        </div>
        <div>
          <dt>Against</dt>
          <dd>{h.evidence_against.length ? cites(h.evidence_against) : "None"}</dd>
        </div>
      </dl>
    </details>
  );
}

export function Hypotheses({ hypotheses, cites }: { hypotheses: Hypothesis[]; cites: CitesFor }) {
  const ranked = [...hypotheses].sort((a, b) => STANDING.indexOf(a.status) - STANDING.indexOf(b.status));
  const standing = ranked.filter((h) => h.status !== "rejected");
  const rejected = ranked.filter((h) => h.status === "rejected");
  const row = (h: Hypothesis) => <Explanation key={h.hypothesis_id} hypothesis={h} cites={cites} />;
  return (
    <>
      <Block title="Competing explanations" note={hypotheses.length > 0 ? `${hypotheses.length} tested` : undefined}>
        {!standing.length && <p>{ranked.length ? "No explanation is still standing." : "No explanation was opened."}</p>}
        <div className="rivals">{standing.map(row)}</div>
      </Block>
      {rejected.length > 0 && (
        <Block title="Rejected explanations" note="Each one with the records against it">
          <details>
            <summary>Show all {rejected.length}</summary>
            <div className="rivals">{rejected.map(row)}</div>
          </details>
        </Block>
      )}
    </>
  );
}

export function TimelineView({ investigation: i, cites }: { investigation: Pack["investigation"]; cites: CitesFor }) {
  return (
    <>
      <Block title="Events" note="Observed, UTC">
        {i.timeline.length === 0 && <p>No verified timeline.</p>}
        <ol className="story wide">
          {i.timeline.map((t, n) => (
            <li key={n} className={t.kind === "failure" ? "failure" : undefined}>
              <time dateTime={t.time}>{moment(t.time)}</time>
              <span>
                {asSentence(t.label)} {cites(t.evidence_ids)}
              </span>
              <small>{pretty(t.kind)}</small>
            </li>
          ))}
        </ol>
      </Block>
      {i.observed_differences.length > 0 && (
        <Block title="From the last success to the first failure">
          {i.observed_differences.map((x) => (
            <Line key={x.attribute} name={pretty(x.attribute)}>
              <code>
                {String(x.healthy)} → {String(x.failing)}
              </code>
            </Line>
          ))}
        </Block>
      )}
    </>
  );
}

export function ImpactView({ pack: p, cites }: { pack: Pack; cites: CitesFor }) {
  const i = p.investigation;
  return (
    <>
      <Travelled steps={i.dependencies?.propagation ?? []} cites={cites} />
      <Block title="Reports and extracts">
        {!i.impact.length && <p>Impact is not verified.</p>}
        {i.impact.map((a) => (
          <Line key={a.asset} name={a.asset} state={asSentence(pretty(a.status)).replace(/\.$/, "")} tone={a.status === "confirmed_affected" ? "bad" : a.status === "at_risk" ? "amber" : ""}>
            {asSentence(a.reason)} {cites(a.evidence_ids)}
          </Line>
        ))}
      </Block>
      <Severity severity={p.observation.severity} cites={cites} />
      {i.dependencies && <Neighbours dependencies={i.dependencies} cites={cites} />}
      {i.edges.length > 0 && (
        <Block title="Recorded links" note="Relations between components, from lineage and run records">
          <Points
            items={i.edges.map((edge) => (
              <>
                {edge.from_handle} → {edge.to_handle}, {edge.verification} {cites(edge.evidence_ids)}
              </>
            ))}
          />
        </Block>
      )}
    </>
  );
}
