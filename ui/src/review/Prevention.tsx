import type { Prevention as Found } from "../api";
import type { CitesFor } from "./cites";
import { asSentence, moment, readable } from "./text";

const LAST = 6;

export function Prevention({ found, cites }: { found: Found; cites: CitesFor }) {
  const shown = found.readings.slice(-LAST);
  return (
    <section className="block prevention" aria-label="Catch it next time">
      <header>
        <h2>Catch it next time</h2>
      </header>
      <p>{readable(found.summary)}</p>
      <dl className="sheet">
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
            <time dateTime={r.time}>{moment(r.time).slice(5)}</time>
            <strong>{r.fires ? "Fires" : "Quiet"}</strong>
            <span>
              {asSentence(r.label)} {cites(r.evidence_ids)}
            </span>
          </li>
        ))}
      </ol>
      {found.limits.map((s) => (
        <p className="muted" key={s}>
          {readable(s)}
        </p>
      ))}
    </section>
  );
}
