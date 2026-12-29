import { useEffect, useState, type ReactNode } from "react";
import { call, type Pack, type TraceEvent } from "../api";
import { Spinner } from "../components/Spinner";
import type { CitesFor } from "./cites";
import { Block, Line, Points } from "./parts";
import { describe } from "./steps";
import { asSentence, moment, pretty, readable } from "./text";

export function Severity({ severity, cites }: { severity: Pack["observation"]["severity"]; cites: CitesFor }) {
  return (
    <Block title={`Severity ${severity.level}`} note={severity.provisional ? "Provisional" : undefined}>
      <p>{asSentence(severity.rule)}</p>
      {(severity.factors ?? []).map((f) => (
        <Line key={f.name} name={f.name} state={f.raises ? "Raises it" : f.recorded ? "Noted" : "Not recorded"} tone={f.raises ? "amber" : ""}>
          {readable(f.finding)} {cites(f.evidence_ids.slice(0, 6))}
        </Line>
      ))}
    </Block>
  );
}

type Dependencies = NonNullable<Pack["investigation"]["dependencies"]>;

export function Travelled({ steps, cites }: { steps: Dependencies["propagation"]; cites: CitesFor }) {
  if (!steps.length) return null;
  return (
    <Block title="How the failure travelled">
      <ol className="chain">
        {steps.map((s) => (
          <li key={s.order}>
            <strong>{s.component}</strong> {s.what} {s.time && <time className="faint">{moment(s.time)} UTC</time>} {cites(s.evidence_ids)}
          </li>
        ))}
      </ol>
    </Block>
  );
}

export function Neighbours({ dependencies: d, cites }: { dependencies: Dependencies; cites: CitesFor }) {
  return (
    <>
      {(["upstream", "downstream"] as const).map(
        (way) =>
          d[way].length > 0 && (
            <Block key={way} title={`${way === "upstream" ? "Upstream" : "Downstream"} of ${d.centre}`}>
              {d[way].map((n) => (
                <Line key={n.component} name={n.component} state={`${pretty(n.component_type)}, ${n.distance} away`}>
                  {readable(n.condition)} {cites(n.evidence_ids)}
                </Line>
              ))}
            </Block>
          ),
      )}
      {d.note && <p className="muted">{d.note}</p>}
    </>
  );
}

export function Known({ knowledge: k, cites }: { knowledge: NonNullable<Pack["knowledge"]>; cites: CitesFor }) {
  const available = Object.entries(k.evidence_available).map(([kind, n]) => `${n} ${pretty(kind)}`);
  const said = (items: { text: string; evidence_ids: string[] }[]) =>
    items.map((s) => (
      <>
        {readable(s.text)} {cites(s.evidence_ids)}
      </>
    ));
  const groups: [string, ReactNode[]][] = [
    ["Inferred, not confirmed", said(k.inferred)],
    ["Assumed", k.assumed],
    ["Evidence that is missing", k.evidence_unavailable],
  ];
  return (
    <>
      {k.confirmed.length > 0 && (
        <details>
          <summary>
            {k.confirmed.length} {k.confirmed.length === 1 ? "statement" : "statements"} confirmed by the records
          </summary>
          <Points items={said(k.confirmed)} />
        </details>
      )}
      <div className="known">
        {groups
          .filter(([, items]) => items.length > 0)
          .map(([title, items]) => (
            <div key={title}>
              <h3>{title}</h3>
              <Points items={items} />
            </div>
          ))}
      </div>
      <p className="muted">Evidence that was available: {available.join(", ") || "none"}.</p>
    </>
  );
}

export function StepList({ events }: { events: TraceEvent[] }) {
  return (
    <ol className="steps">
      {events.map((e) => {
        const step = describe(e);
        return (
          <li key={e.seq}>
            <time dateTime={e.ts}>{new Date(e.ts).toISOString().slice(11, 19)}</time>
            <strong className={step.tone === "warn" ? "amber" : undefined}>{step.title}</strong>
            <div>
              {step.text}
              {step.evidence.length > 0 && <small>{step.evidence.join(", ")}</small>}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

const KINDS = {
  Everything: () => true,
  "Sources read": (e: TraceEvent) => ["read_completed", "read_denied", "source_collected"].includes(e.type),
  Hypotheses: (e: TraceEvent) => e.type.startsWith("hypothesis_"),
  Decisions: (e: TraceEvent) =>
    !["check_selected", "read_completed", "source_collected"].includes(e.type) && !e.type.startsWith("hypothesis_"),
};

export function Steps({ runId }: { runId: string }) {
  const [events, setEvents] = useState<TraceEvent[] | null>(null);
  const [kind, setKind] = useState<keyof typeof KINDS>("Everything");
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    async function load() {
      const all: TraceEvent[] = [];
      try {
        for (;;) {
          const page = await call<TraceEvent[]>(`/runs/${runId}/events?after_seq=${all.at(-1)?.seq ?? 0}`);
          all.push(...page);
          if (page.length < 500) break;
        }
        if (live) setEvents(all);
      } catch {
        if (live) setFailed(true);
      }
    }
    void load();
    return () => {
      live = false;
    };
  }, [runId]);
  const shown = (events ?? []).filter(KINDS[kind]);
  return (
    <Block
      title="Every step, in order"
      note={
        <div className="segment" role="group" aria-label="Kind of step">
          {(Object.keys(KINDS) as (keyof typeof KINDS)[]).map((k) => (
            <button key={k} aria-pressed={kind === k} onClick={() => setKind(k)}>
              {k}
            </button>
          ))}
        </div>
      }
    >
      {failed && <p role="alert">The steps could not be loaded. Open the full trace above instead.</p>}
      {!failed && !events && <Spinner label="Loading the steps" />}
      {events && (
        <p className="muted">
          {shown.length} of {events.length} steps, times in UTC
        </p>
      )}
      <StepList events={shown} />
    </Block>
  );
}
