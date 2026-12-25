import type { ReactNode } from "react";
import { Check, X } from "lucide-react";
import type { Rehearsal as Tried } from "../api";
import { asSentence, readable } from "./text";

const VERDICT: Record<Tried["status"], string> = {
  confirmed: "Fails without the change, works with it",
  runs: "Fails without the change, runs with it",
  fails: "Still fails with the change",
  differs: "The change alters the output",
  not_reproduced: "Failure not reproduced",
  unavailable: "Not rehearsed",
};
const BAD = new Set<Tried["status"]>(["fails", "differs", "not_reproduced"]);

export function Rehearsal({ tried, cites }: { tried: Tried; cites: (ids: string[]) => ReactNode }) {
  return (
    <section className="rehearsal" aria-label="Rehearsal of the change">
      <h3>
        Rehearsal <span className={BAD.has(tried.status) ? "tag amber" : "tag"}>{VERDICT[tried.status]}</span>
      </h3>
      <p>
        {readable(tried.summary)} {cites(tried.evidence_ids)}
      </p>
      {tried.steps.length > 0 && (
        <ol>
          {tried.steps.map((s) => (
            <li key={s.step} className={s.ran ? "ran" : "stopped"}>
              <span>{s.title}</span>
              <strong>
                {s.ran ? <Check size={16} aria-hidden="true" /> : <X size={16} aria-hidden="true" />}
                {asSentence(s.outcome)}
              </strong>
              {s.step === "now" && !s.ran && tried.recorded_error && (
                <small>
                  On record: <q>{tried.recorded_error}</q>
                </small>
              )}
              {s.ran && s.columns.length > 0 && <small>{s.columns.join(", ")}</small>}
            </li>
          ))}
        </ol>
      )}
      {tried.assumptions.length > 0 && (
        <details>
          <summary>What this does and does not show</summary>
          <ul>
            {tried.assumptions.map((a) => (
              <li key={a}>{readable(a)}</li>
            ))}
          </ul>
          {tried.engine && (
            <p>
              Run by {tried.engine} in {Math.round(tried.runtime_ms)} ms, apart from every system under investigation.
            </p>
          )}
        </details>
      )}
    </section>
  );
}
