import { useState, type ReactNode } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { FlaskConical, Undo2 } from "lucide-react";
import type { Challenge, Pack, Scenario } from "../api";
import { DIAGNOSIS, PROPOSAL, ROLES, asSentence, heldConditions, readable, settled } from "./text";

type Cites = (ids: string[]) => ReactNode;

function Outcome({
  title,
  tag,
  hypothetical = false,
  rows,
}: {
  title: string;
  tag: string;
  hypothetical?: boolean;
  rows: { name: string; value: string; changed?: boolean }[];
}) {
  return (
    <section className={hypothetical ? "outcome hypothetical" : "outcome"} aria-label={`${title}, ${tag.toLowerCase()}`}>
      <h3>
        {title} <span className="tag">{tag}</span>
      </h3>
      <dl>
        {rows.map((r) => (
          <div key={r.name}>
            <dt>{r.name}</dt>
            <dd className={r.changed ? "moved" : undefined}>
              {r.value}
              {r.changed && <span className="unseen"> (changed)</span>}
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function Compared({ challenge, scenario: s, cites }: { challenge: Challenge; scenario: Scenario; cites: Cites }) {
  const { before, lost } = heldConditions(challenge, s);
  const { shown, others } = settled(s);
  return (
    <>
      <div className="versus">
        <Outcome
          title="Original decision"
          tag="Official"
          rows={[
            { name: "Diagnosis", value: DIAGNOSIS.cause_supported },
            { name: "Cause confidence", value: challenge.cause_grade },
            { name: "Proposal", value: "Change proposed" },
            { name: "Conditions that hold", value: `${before} of ${before}` },
          ]}
        />
        <Outcome
          title="Without this source"
          tag="Hypothetical"
          hypothetical
          rows={[
            { name: "Diagnosis", value: DIAGNOSIS[s.diagnosis], changed: s.diagnosis !== "cause_supported" },
            { name: "Cause confidence", value: s.cause_grade, changed: s.cause_grade !== challenge.cause_grade },
            { name: "Proposal", value: PROPOSAL[s.proposal], changed: s.proposal !== "still_supported" },
            { name: "Conditions that hold", value: `${before - lost} of ${before}`, changed: lost > 0 },
          ]}
        />
      </div>
      <p className="lead" role="status">
        {readable(s.explanation)}
      </p>
      {shown.length > 0 && (
        <>
          <h3>What changed</h3>
          {shown.map((p) => (
            <div className="premise" key={p.premise_id}>
              <strong>{p.question}</strong>
              <span className="move">
                {p.before} → {p.after}
              </span>
              <p>
                {asSentence(p.finding)} {cites(p.evidence_ids)}
              </p>
            </div>
          ))}
          {others > 0 && (
            <p className="hint">
              {others} further {others === 1 ? "condition" : "conditions"} could then not be checked either.
            </p>
          )}
        </>
      )}
      {s.lost_statements.length > 0 && (
        <>
          <h3>No longer shown</h3>
          <ul>
            {s.lost_statements.map((t) => (
              <li key={t}>{readable(t)}</li>
            ))}
          </ul>
        </>
      )}
      <h3>Still supported by</h3>
      {s.kept_statements.length > 0 && (
        <ul>
          {s.kept_statements.slice(0, 4).map((t) => (
            <li key={t}>{readable(t)}</li>
          ))}
        </ul>
      )}
      <p>{s.remaining_ids.length ? cites(s.remaining_ids) : "No record is left that supports it."}</p>
      {s.request && s.proposal !== "still_supported" && (
        <p>
          <strong>This would settle it:</strong> {readable(s.request)}
        </p>
      )}
    </>
  );
}

/** Opens over the page, so nothing hypothetical can be approved, exported or saved from here. */
export function ChallengeThisFix({
  pack,
  cites,
  recordOpen = false,
  closeRecord = () => {},
}: {
  pack: Pack;
  cites: Cites;
  recordOpen?: boolean;
  closeRecord?: () => void;
}) {
  const challenge = pack.challenge;
  const [chosen, choose] = useState(0);
  const proposed = pack.recommendation.status === "proposed_not_applied";
  if (!challenge || challenge.status !== "available" || !challenge.scenarios.length) {
    const reason = challenge?.reason ?? (proposed ? "this revision was made before the comparison existed" : null);
    return reason ? <p className="hint">Challenge this fix is not available: {reason.replace(/\.$/, "")}.</p> : null;
  }
  const scenario = challenge.scenarios[chosen] ?? challenge.scenarios[0];
  return (
    <Dialog.Root onOpenChange={(open) => open && choose(0)}>
      <Dialog.Trigger className="challenge">
        <FlaskConical size={15} />
        Challenge this fix
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="veil" />
        <Dialog.Content
          className="modal bench"
          onEscapeKeyDown={(event) => {
            // A record opens above this panel, and Escape has to close that one first.
            if (!recordOpen) return;
            event.preventDefault();
            closeRecord();
          }}
          onInteractOutside={(event) => recordOpen && event.preventDefault()}
        >
          <div className="bench-head">
            <div>
              <Dialog.Title>Challenge this fix</Dialog.Title>
              <Dialog.Description>
                Leave out one source that Tracer read, and see what it would then decide. The official result, its
                exports and its history stay as they are.
              </Dialog.Description>
            </div>
            <Dialog.Close className="return">
              <Undo2 size={15} />
              Return to original
            </Dialog.Close>
          </div>
          <fieldset className="leave-out">
            <legend>Leave out</legend>
            {challenge.scenarios.map((s, n) => (
              <label key={s.scenario_id}>
                <input type="radio" name="scenario" checked={n === chosen} onChange={() => choose(n)} />
                <span>
                  <strong>{s.excluded.label}</strong>
                  <small>
                    {ROLES[s.role]}
                    {s.excluded.evidence_ids.length > 1 && ` · ${s.excluded.evidence_ids.length} copies, left out together`}
                  </small>
                </span>
              </label>
            ))}
          </fieldset>
          {scenario && <Compared challenge={challenge} scenario={scenario} cites={cites} />}
          <details>
            <summary>What this comparison does not show</summary>
            <ul>
              {challenge.limitations.map((x) => (
                <li key={x}>{x}</li>
              ))}
            </ul>
          </details>
          <p className="hint">
            Worked out from the stored records in {Math.max(1, Math.round(challenge.runtime_ms))} ms, with{" "}
            {challenge.source_reads} source reads and {challenge.model_calls} model calls · {challenge.policy_version}
          </p>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
