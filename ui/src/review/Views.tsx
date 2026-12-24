import { useEffect, useState, type ReactNode } from "react";
import { call, type Pack, type TraceEvent } from "../api";
import { describe } from "./steps";

type Cites = (ids: string[]) => ReactNode;
const pretty = (s: string) => s.replaceAll("_", " ");
const clock = (s: string | null) => (s ? new Date(s).toISOString().slice(0, 16).replace("T", " ") : "");

export function Severity({ severity, cites }: { severity: Pack["observation"]["severity"]; cites: Cites }) {
  return (
    <>
      <h3>
        Severity {severity.level}
        {severity.provisional && " · provisional"}
      </h3>
      <p>{severity.rule}</p>
      {(severity.factors ?? []).map((f) => (
        <div className="line" key={f.name}>
          <strong>{f.name}</strong>
          <span className={f.raises ? "amber" : ""}>
            {f.raises ? "Raises it" : f.recorded ? "Noted" : "Not recorded"}
          </span>
          <div>
            {f.finding} {cites(f.evidence_ids.slice(0, 6))}
          </div>
        </div>
      ))}
    </>
  );
}

export function Travelled({ steps, cites }: { steps: Step[]; cites: Cites }) {
  if (!steps.length) return null;
  return (
    <>
      <h2>How the failure travelled</h2>
      {steps.map((s) => (
        <div className="chain" key={s.order}>
          <span className="num">{s.order}</span>
          <div>
            <strong>{s.component}</strong> {s.what} {s.time && <time>{clock(s.time)} UTC</time>}{" "}
            {cites(s.evidence_ids)}
          </div>
        </div>
      ))}
    </>
  );
}
type Dependencies = NonNullable<Pack["investigation"]["dependencies"]>;
type Step = Dependencies["propagation"][number];

export function Neighbours({ dependencies: d, cites }: { dependencies: Dependencies; cites: Cites }) {
  return (
    <>
      {(["upstream", "downstream"] as const).map(
        (way) =>
          d[way].length > 0 && (
            <div key={way}>
              <h3>
                {way === "upstream" ? "Upstream" : "Downstream"} of {d.centre}
              </h3>
              {d[way].map((n) => (
                <div className="line" key={n.component}>
                  <strong>{n.component}</strong>
                  <span>
                    {n.component_type}, {n.distance} away
                  </span>
                  <div>
                    {n.condition} {cites(n.evidence_ids)}
                  </div>
                </div>
              ))}
            </div>
          ),
      )}
      {d.note && <p>{d.note}</p>}
    </>
  );
}

export function Known({ knowledge: k, cites }: { knowledge: NonNullable<Pack["knowledge"]>; cites: Cites }) {
  const available = Object.entries(k.evidence_available).map(([kind, n]) => `${n} ${pretty(kind)}`);
  const list = (title: string, items: ReactNode[]) =>
    items.length > 0 && (
      <>
        <h3>{title}</h3>
        <ul>
          {items.map((item, n) => (
            <li key={n}>{item}</li>
          ))}
        </ul>
      </>
    );
  const said = (items: { text: string; evidence_ids: string[] }[]) =>
    items.map((s) => (
      <>
        {s.text} {cites(s.evidence_ids)}
      </>
    ));
  return (
    <>
      {list("Confirmed by the records", said(k.confirmed))}
      {list("Inferred, not confirmed", said(k.inferred))}
      {list("Assumed", k.assumed)}
      {list("Evidence that is missing", k.evidence_unavailable)}
      <h3>Evidence that was available</h3>
      <p>{available.join(", ") || "None"}</p>
    </>
  );
}

export function StepList({ events }: { events: TraceEvent[] }) {
  return (
    <>
      {events.map((e) => {
        const step = describe(e);
        return (
          <div className="line step" key={e.seq}>
            <time>{new Date(e.ts).toISOString().slice(11, 19)}</time>
            <strong className={step.tone === "warn" ? "amber" : ""}>{step.title}</strong>
            <div>
              {step.text}
              {step.evidence.length > 0 && <small>{step.evidence.join(", ")}</small>}
            </div>
          </div>
        );
      })}
    </>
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
    <>
      <h2>What the agent did, in order</h2>
      <div className="actions" role="group" aria-label="Kind of step">
        {(Object.keys(KINDS) as (keyof typeof KINDS)[]).map((k) => (
          <button key={k} aria-pressed={kind === k} onClick={() => setKind(k)}>
            {k}
          </button>
        ))}
      </div>
      {failed && <p role="alert">The steps could not be loaded. The full trace is under Run.</p>}
      {!failed && !events && <p>Loading the steps…</p>}
      {events && (
        <p>
          {shown.length} of {events.length} steps · times are UTC
        </p>
      )}
      <StepList events={shown} />
    </>
  );
}
