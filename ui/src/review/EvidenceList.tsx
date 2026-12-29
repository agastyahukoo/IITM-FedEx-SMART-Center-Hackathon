import { Search } from "lucide-react";
import { useState } from "react";
import type { Pack } from "../api";
import { Block } from "./parts";
import { moment, pretty } from "./text";

export function EvidenceList({ evidence, show }: { evidence: Pack["evidence"]; show: (id: string) => void }) {
  const [query, setQuery] = useState("");
  const words = query.trim().toLowerCase();
  const records = evidence.records.filter((e) => [e.evidence_id, e.source_type, e.capability, e.origin_key, e.excerpt].join(" ").toLowerCase().includes(words));
  const sums = evidence.derivations.filter((e) => [e.derivation_id, e.kind, e.method].join(" ").toLowerCase().includes(words));
  return (
    <>
      <Block
        title="Source records"
        note={
          <label className="search">
            <Search size={16} aria-hidden="true" />
            <input type="search" aria-label="Search evidence" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search records" />
          </label>
        }
      >
        <p className="muted">
          {records.length} of {evidence.records.length} records. Personal data and secrets are masked.
        </p>
        {records.length > 0 && (
          <ul className="records">
            {records.map((e) => (
              <li key={e.evidence_id}>
                <button onClick={() => show(e.evidence_id)}>
                  <code>{e.evidence_id}</code>
                  <strong>
                    {pretty(e.source_type)} {e.flags.length > 0 && <span className="tag warn">Flagged</span>}
                  </strong>
                  <span>{e.excerpt || e.capability}</span>
                  <time dateTime={e.event_time ?? undefined}>{moment(e.event_time)}</time>
                </button>
              </li>
            ))}
          </ul>
        )}
      </Block>
      {sums.length > 0 && (
        <Block title="Calculations" note="Worked out from the records">
          <ul className="records">
            {sums.map((e) => (
              <li key={e.derivation_id}>
                <button onClick={() => show(e.derivation_id)}>
                  <code>{e.derivation_id}</code>
                  <strong>{pretty(e.kind)}</strong>
                </button>
              </li>
            ))}
          </ul>
        </Block>
      )}
    </>
  );
}
