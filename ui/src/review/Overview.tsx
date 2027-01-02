import { ArrowRight, ChevronRight, FileCode2, FileSearch, FlaskConical, ShieldCheck } from "lucide-react";
import { useState, type ReactNode } from "react";
import type { Brief, Pack } from "../api";
import { Ask } from "./Ask";
import { behindCause } from "./cause";
import { ChallengeThisFix } from "./Challenge";
import type { CitesFor } from "./cites";
import { Diff } from "./Diff";
import { claimName, responseOf } from "./labels";
import { Block, Grade, Points } from "./parts";
import { storyOf } from "./story";
import { asSentence, moment, pretty, readable } from "./text";
import { Known } from "./Views";

interface Props {
  pack: Pack;
  brief: Brief;
  cites: CitesFor;
  records: CitesFor;
  show: (id: string) => void;
  recordOpen: boolean;
  go: (section: "checks" | "code" | "timeline") => void;
}

function Story({ pack, cites, go }: Pick<Props, "pack" | "cites" | "go">) {
  const { events, left } = storyOf(pack);
  if (!events.length) return null;
  const failed = pack.observation.locations.first_failing_time;
  return (
    <Fold title="What happened" note={`${events.length + left} events, in order`}>
      <ol className="story">
        {events.map((e, n) => (
          <li key={n} className={e.kind === "failure" ? "failure" : failed && e.time > failed ? "later" : undefined}>
            <time dateTime={e.time}>{moment(e.time)}</time>
            <span>
              {asSentence(e.label)} {cites(e.evidence_ids)}
            </span>
          </li>
        ))}
      </ol>
      {left > 0 && (
        <button className="link" onClick={() => go("timeline")}>
          {left} more in the timeline
        </button>
      )}
    </Fold>
  );
}

function Advice({ pack, brief, cites, show, recordOpen, go }: Props) {
  const r = pack.recommendation;
  const change = r.proposed_change;
  const response = responseOf(r);
  const open = r.decision?.premises.find((p) => p.result !== "supported" && p.stage === "before_proposing" && p.needed);
  const against = [...new Set(r.decision?.premises.filter((p) => p.result === "contradicted").flatMap((p) => p.conflicting_ids ?? []) ?? [])];
  const withheld = brief.proposed ? null : r.withheld_reason;
  const missing = r.withheld_reason ?? pack.diagnosis.missing_checks[0] ?? pack.diagnosis.open_questions[0];
  return (
    <Block
      title={response.title}
      className="card advice"
      note={brief.advice_confidence ? <Grade grade={brief.advice_confidence} none="Not assessed" of="advice" /> : <span className={`tag ${response.tone}`}>{response.state}</span>}
    >
      {withheld ? (
        <p className="lead">
          {asSentence(withheld)} {!against.length && cites((open?.evidence_ids ?? brief.blocker?.evidence_ids ?? []).slice(0, 4))}
        </p>
      ) : (
        <p className="lead">{readable(brief.response)}</p>
      )}
      {withheld && against.length > 0 && (
        <p className="against">
          <FileSearch size={15} aria-hidden="true" /> {against.length === 1 ? "Conflicting record" : "Conflicting records"} {cites(against)}
        </p>
      )}
      {change && <Diff change={change} brief />}
      {!brief.proposed && missing && (
        <div className="question">
          <h3>{open ? "What would settle it" : "What is missing"}</h3>
          <p>
            {asSentence(open?.needed ?? brief.blocker?.text ?? missing)} {cites(open?.evidence_ids ?? brief.blocker?.evidence_ids ?? [])}
          </p>
        </div>
      )}
      {change && r.rehearsal?.steps.length ? (
        <p className="tried">
          <FlaskConical size={15} aria-hidden="true" /> {readable(r.rehearsal.summary)}
        </p>
      ) : null}
      <div className="actions">
        <button className="btn small" onClick={() => go("code")}>
          <FileCode2 size={15} aria-hidden="true" /> Open the code
        </button>
        <button className="btn small" onClick={() => go("checks")}>
          <ShieldCheck size={15} aria-hidden="true" /> Risks and checks
        </button>
        <ChallengeThisFix pack={pack} cites={cites} recordOpen={recordOpen} closeRecord={() => show("")} />
      </div>
    </Block>
  );
}

function Leads({ leads, cites }: { leads: NonNullable<Pack["diagnosis"]["leads"]>; cites: CitesFor }) {
  if (!leads.length) return null;
  return (
    <Block title="Leads to check" className="leads" note="Suggested by the model, not confirmed">
      <ol>
        {leads.map((lead) => (
          <li key={lead.explanation}>
            <strong>{lead.explanation}</strong>
            <p>
              {lead.reason} {cites(lead.evidence_ids)}
            </p>
            <p className="next">
              <ArrowRight size={14} aria-hidden="true" /> {lead.check}
            </p>
          </li>
        ))}
      </ol>
    </Block>
  );
}

function Chain({ pack, cites }: Pick<Props, "pack" | "cites">) {
  const links = pack.diagnosis.causal_links;
  const [doubt, setDoubt] = useState(false);
  const shown = links.every((l) => l.status === "established");
  const count = `${links.length} ${links.length === 1 ? "link" : "links"} from the symptom to the cause`;
  return (
    <Fold title="Evidence chain" note={links.length ? `${count}${shown ? ", each shown by records" : ""}` : "No causal link was established"}>
      <ol className="chain">
        {links.map((l) => (
          <li key={l.claim_id}>
            <div className="said">
              <span>
                {readable(l.statement)} {cites(l.supporting_ids)}
              </span>
              {!shown && <span className={`tag ${l.status === "established" ? "good" : "warn"}`}>{claimName({ status: l.status as "established" })}</span>}
            </div>
            {doubt && (
              <p className="muted">
                {asSentence(l.reversing_evidence)} {cites(l.counterevidence_ids)}
              </p>
            )}
          </li>
        ))}
      </ol>
      {links.length > 0 && (
        <button className="btn small" aria-expanded={doubt} onClick={() => setDoubt(!doubt)}>
          {doubt ? "Hide what could change each link" : "Show what could change each link"}
        </button>
      )}
    </Fold>
  );
}

function Fold({ title, note, children }: { title: string; note: string; children: ReactNode }) {
  return (
    <details className="fold">
      <summary>
        <ChevronRight size={16} aria-hidden="true" />
        <strong>{title}</strong>
        <span>{note}</span>
      </summary>
      <div>{children}</div>
    </details>
  );
}

const SENTENCE = /^(.+?[.!?][”"’)]?)\s+(?=[A-Z“"\w])/s;

function lead(cause: string): [string, string] {
  const first = SENTENCE.exec(cause)?.[1];
  return first && first.length > 24 ? [first, cause.slice(first.length).trim()] : [cause, ""];
}

export function Overview(props: Props) {
  const { pack, brief, cites, show, go } = props;
  const { diagnosis: d, investigation: i, observation: o } = pack;
  const past = i.history_hints ?? [];
  const doubts = [...d.grade_reasons, ...(pack.knowledge ? [] : d.missing_checks), ...d.open_questions];
  const said = (items: { text: string; evidence_ids: string[] }[]): ReactNode[] =>
    items.map((s) => (
      <>
        {asSentence(s.text)} {cites(s.evidence_ids)}
      </>
    ));
  const [first, rest] = lead(readable(brief.cause));
  const why = props.records(behindCause(d).slice(0, 6));
  return (
    <>
      <section className="summary" aria-label="Summary of the incident">
        <div>
          <Block title="Why it failed" className="why" note={<Grade grade={brief.cause_confidence} none="Not assessed" of="cause" />}>
            <p className="lead">
              {first} {!rest && why}
            </p>
            {rest && (
              <p className="muted">
                {rest} {why}
              </p>
            )}
            {brief.decisive && (
              <button className="link" onClick={() => show(brief.decisive?.evidence_id ?? "")}>
                <FileSearch size={15} aria-hidden="true" /> Open the deciding record: {brief.decisive.text.toLowerCase()} {brief.decisive.evidence_id}
              </button>
            )}
          </Block>
          <Leads leads={d.leads ?? []} cites={cites} />
          <Advice {...props} />
        </div>
        <aside className="aside">
          <Block title="Before you decide">
            <dl className="weigh">
              <div>
                <dt>Strongest objection</dt>
                <dd>
                  {readable(brief.objection.text)} {props.records(brief.objection.evidence_ids)}
                </dd>
              </div>
              {(brief.proposed || !pack.recommendation.withheld_reason) && (
                <div>
                  <dt>{brief.proposed ? "Settle first" : "What stops a change"}</dt>
                  <dd>
                    {brief.blocker ? readable(brief.blocker.text) : "Nothing"} {brief.blocker && props.records(brief.blocker.evidence_ids)}
                  </dd>
                </div>
              )}
              <div>
                <dt>Who is affected</dt>
                <dd>
                  {readable(brief.consequence.text)} {props.records(brief.consequence.evidence_ids)}
                </dd>
              </div>
            </dl>
          </Block>
          <Ask pack={pack} cites={cites} />
        </aside>
      </section>
      <section className="folds" aria-label="More about this incident">
        <Story pack={pack} cites={cites} go={go} />
        <Chain pack={pack} cites={cites} />
        <Fold title="What is known, what is uncertain" note={doubts.length ? `${doubts.length} open ${doubts.length === 1 ? "point" : "points"}, and the signals behind this incident` : "And the signals behind this incident"}>
          {pack.knowledge && (
            <Block title="What is known">
              <Known knowledge={pack.knowledge} cites={cites} />
            </Block>
          )}
          {doubts.length > 0 && (
            <Block title="Confidence and uncertainty">
              <Points items={doubts.map(asSentence)} />
            </Block>
          )}
          {past.length > 0 && (
            <Block title="Similar past incidents" note="They guide the search and are never evidence for this cause">
              <Points
                items={past.map((h) => (
                  <>
                    <strong>{h.incident_id}</strong>, {h.summary}. {h.similarity.join("; ")} {h.evidence_id && cites([h.evidence_id])}
                  </>
                ))}
              />
            </Block>
          )}
          <Block title="Signals in this incident">
            <Points items={o.alerts.map((a) => <><strong>{pretty(a.rule)}</strong>, {readable(a.grouping_reason)} {cites(a.evidence_ids)}</>)} />
            {(o.separate_issues ?? []).length > 0 && (
              <>
                <h3>Kept apart from this incident</h3>
                <Points items={said(o.separate_issues ?? [])} />
              </>
            )}
          </Block>
        </Fold>
      </section>
    </>
  );
}
