import { Check } from "lucide-react";
import { useEffect, useState } from "react";
import { call, type TraceEvent } from "../api";
import { Spinner } from "../components/Spinner";
import { STAGES, tally } from "./progress";
import { StepList } from "./Views";

const SHOWN = 12;

export function Progress({ runId, asset }: { runId: string; asset: string | null }) {
  const [events, setEvents] = useState<TraceEvent[]>([]);
  useEffect(() => {
    let live = true;
    let after = 0;
    let timer: number;
    async function read() {
      const fresh = await call<TraceEvent[]>(`/runs/${runId}/events?after_seq=${after}`).catch(() => []);
      if (live && fresh.length) {
        after = fresh[fresh.length - 1]?.seq ?? after;
        setEvents((prev) => [...prev, ...fresh]);
      }
      if (live) timer = window.setTimeout(() => void read(), 500);
    }
    void read();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [runId]);
  const seen = tally(events);
  const facts = [
    ["Sources read", seen.reads],
    ["Records found", seen.records],
    ["Open explanations", seen.open],
  ] as const;
  return (
    <section className="progress" aria-labelledby="progress-title">
      <div className="page-head">
        <div>
          <h1 id="progress-title">Investigating</h1>
          <p>{asset ?? "The affected component is not known yet."}</p>
        </div>
        <dl className="facts">
          {facts.map(([name, value]) => (
            <div key={name}>
              <dt>{name}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
      </div>
      <ol className="stages" aria-label="Stages">
        {STAGES.map((s, n) => (
          <li key={s.id} className={n < seen.stage ? "done" : n === seen.stage ? "now" : undefined} aria-current={n === seen.stage ? "step" : undefined}>
            <strong>
              {n < seen.stage && <Check size={14} aria-hidden="true" />}
              {s.label}
            </strong>
            <small>{s.text}</small>
          </li>
        ))}
      </ol>
      {(seen.blocked.length > 0 || seen.fallbacks.length > 0) && (
        <div className="callout">
          {seen.blocked.length > 0 && <p>Could not be read: {seen.blocked.join(", ")}</p>}
          {seen.fallbacks.length > 0 && <p>Continuing without: {seen.fallbacks.join("; ")}</p>}
        </div>
      )}
      <div className="doing" role="status">
        <Spinner label={seen.question || "Starting the investigation"} />
      </div>
      <StepList events={events.slice(-SHOWN)} />
    </section>
  );
}
