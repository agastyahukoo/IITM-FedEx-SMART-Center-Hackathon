import type { ReactNode } from "react";
import type { Prevention as Found } from "../api";
import { asSentence, readable } from "./text";

const LAST = 6;

export function Prevention({ found, cites }: { found: Found; cites: (ids: string[]) => ReactNode }) {
  const shown = found.readings.slice(-LAST);
  return (
    <section className="prevention" aria-label="Catch it next time">
      <h3>Catch it next time</h3>
      <p>{readable(found.summary)}</p>
      <dl>
        <div>
          <dt>Check</dt>
          <dd>{readable(found.rule)}</dd>
        </div>
        <div>
          <dt>When</dt>
          <dd>{asSentence(found.runs)}</dd>
        </div>
      </dl>
      <ol aria-label="The check replayed over the records">
        {shown.map((r) => (
          <li key={r.time + r.label} className={r.fires ? "fires" : undefined}>
            <time dateTime={r.time}>{new Date(r.time).toISOString().slice(5, 16).replace("T", " ")}</time>
            <strong>{r.fires ? "Fires" : "Quiet"}</strong>
            <span>
              {asSentence(r.label)} {cites(r.evidence_ids)}
            </span>
          </li>
        ))}
      </ol>
      {found.limits.map((s) => (
        <p className="hint" key={s}>
          {readable(s)}
        </p>
      ))}
    </section>
  );
}
