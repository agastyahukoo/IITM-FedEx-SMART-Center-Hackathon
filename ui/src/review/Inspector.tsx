import * as Dialog from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import type { ReactNode } from "react";
import type { Pack } from "../api";
import { sourcePlace } from "../sources";
import { Cites } from "./cites";
import { claimName } from "./labels";
import { fieldsOf, moment, pretty } from "./text";
import { useReturnFocus } from "../components/useReturnFocus";

function Excerpt({ text }: { text: string }) {
  const fields = fieldsOf(text);
  if (!fields) return <pre>{text}</pre>;
  return (
    <dl className="record-text">
      {fields.map(([name, value], n) => (
        <div key={n}>
          <dt>{name}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function Fact({ name, children }: { name: string; children: ReactNode }) {
  return (
    <div>
      <dt>{name}</dt>
      <dd>{children}</dd>
    </div>
  );
}

export function Inspector({ pack: p, opened, show }: { pack: Pack; opened: string; show: (id: string) => void }) {
  const focus = useReturnFocus();
  const record = p.evidence.records.find((e) => e.evidence_id === opened);
  const derived = p.evidence.derivations.find((e) => e.derivation_id === opened);
  const claim = p.diagnosis.claims.find((c) => c.claim_id === opened);
  const hypothesis = p.investigation.hypotheses.find((h) => h.hypothesis_id === opened);
  const kind = record ? "Evidence" : derived ? "Calculation" : claim ? "Claim" : hypothesis ? "Hypothesis" : "Reference";
  const nature = record
    ? ["Observed", "good"]
    : derived
      ? ["Calculated from records", ""]
      : claim
        ? [claimName(claim), claim.status === "established" ? "good" : "warn"]
        : hypothesis
          ? [pretty(hypothesis.status), ""]
          : ["Not in this package", "warn"];
  const place = record && sourcePlace(record.locator);
  const users = record || derived ? p.diagnosis.claims.filter((c) => c.supporting_ids.includes(opened) || c.conflicting_ids?.includes(opened)) : [];
  const calculations = record ? p.evidence.derivations.filter((d) => d.inputs.includes(opened)).map((d) => d.derivation_id) : [];
  const cites = (ids: string[]) => <Cites ids={ids} show={show} />;
  return (
    <Dialog.Root
      open={!!opened}
      onOpenChange={(open) => {
        if (!open) show("");
      }}
    >
      <Dialog.Portal>
        <Dialog.Overlay className="veil" />
        <Dialog.Content {...focus} className="modal drawer inspector">
          <header>
            <Dialog.Title>
              {kind} {opened}
            </Dialog.Title>
            <span className={`tag ${nature[1]}`}>{nature[0]}</span>
            <Dialog.Close className="icon-btn" aria-label="Close evidence">
              <X size={17} aria-hidden="true" />
            </Dialog.Close>
          </header>
          <Dialog.Description className="lead">
            {record
              ? pretty(record.source_type)
              : derived
                ? pretty(derived.kind)
                : claim
                  ? claim.statement
                  : hypothesis
                    ? hypothesis.description || pretty(hypothesis.mechanism)
                    : "This package does not contain the reference."}
          </Dialog.Description>
          {record && (
            <>
              <dl className="sheet">
                <Fact name="Source">{place ? `${place.connector} · ${place.resource}` : record.origin_key}</Fact>
                <Fact name="Read with">
                  <code>{record.capability}</code>
                </Fact>
                <Fact name="Event time">{record.event_time ? `${moment(record.event_time)} UTC` : "Not stated"}</Fact>
                {place?.observed_at && <Fact name="Read at">{moment(place.observed_at)} UTC</Fact>}
                <Fact name="Revision">{record.revision || "Not stated"}</Fact>
                {place?.url && (
                  <Fact name="Original">
                    <a href={place.url} target="_blank" rel="noreferrer noopener">
                      Open the original record
                    </a>
                  </Fact>
                )}
              </dl>
              {record.flags.length > 0 && (
                <p className="callout">Flagged: {[...new Set(record.flags.map((f) => pretty(String(f.kind))))].join(", ")}. The text is kept as a quotation and never followed.</p>
              )}
              <h3>Sanitized record</h3>
              {record.excerpt ? <Excerpt text={record.excerpt} /> : <p>{record.excerpt_omitted_reason || "Excerpt withheld"}</p>}
              {record.redactions.length > 0 && <p className="faint">Masked: {[...new Set(record.redactions.map((r) => pretty(String(r))))].join(", ")}</p>}
            </>
          )}
          {derived && (
            <>
              <p>{derived.method}</p>
              <h3>Worked out from</h3>
              {cites(derived.inputs)}
              <h3>Result</h3>
              <pre>{JSON.stringify(derived.result, null, 2)}</pre>
            </>
          )}
          {claim && (
            <>
              <p className="faint">Written by {claim.origin === "model" ? "the model, checked by rules" : "rules"}</p>
              <h3>Supported by</h3>
              {claim.supporting_ids.length ? cites(claim.supporting_ids) : <p>Nothing cited</p>}
              {!!claim.conflicting_ids?.length && (
                <>
                  <h3>Conflicting</h3>
                  {cites(claim.conflicting_ids)}
                </>
              )}
            </>
          )}
          {hypothesis && (
            <>
              {hypothesis.closure_reason && <p>{hypothesis.closure_reason}</p>}
              <h3>For</h3>
              {hypothesis.evidence_for.length ? cites(hypothesis.evidence_for) : <p>None</p>}
              <h3>Against</h3>
              {hypothesis.evidence_against.length ? cites(hypothesis.evidence_against) : <p>None</p>}
            </>
          )}
          {users.length > 0 && (
            <>
              <h3>Used by</h3>
              <ul className="used">
                {users.map((c) => (
                  <li key={c.claim_id}>
                    {cites([c.claim_id])} {c.statement}
                  </li>
                ))}
              </ul>
            </>
          )}
          {calculations.length > 0 && (
            <>
              <h3>Used in calculations</h3>
              {cites(calculations)}
            </>
          )}
          {record && (
            <details>
              <summary>Exact location</summary>
              <pre>{JSON.stringify(record.locator, null, 2)}</pre>
            </details>
          )}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
