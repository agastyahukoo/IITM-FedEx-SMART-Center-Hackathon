import { CheckCircle2, Loader2, MinusCircle, XCircle } from "lucide-react";
import { checkRows, EXPECTED_CHECKS, plainFailure } from "./verifyText";
import type { VerificationJob } from "./types";
import styles from "./VerifyChecklist.module.css";

export function VerifyChecklist({ job, explain = true }: { job: VerificationJob | null; explain?: boolean }) {
  const result = job?.state === "done" ? job.result : undefined;
  const rows = result ? checkRows(result) : EXPECTED_CHECKS.map((check) => ({ ...check, passed: false, detail: "" }));
  const firstFailure = result?.checks.find((check) => !check.passed)?.check_id;
  return (
    <div>
      <ul className={styles.list} aria-label="Verification checks">
        {rows.map((row) => {
          const ran = result?.checks.some((check) => check.check_id === row.check_id) ?? false;
          const state = !result ? "running" : row.passed ? "passed" : ran ? "failed" : "skipped";
          return (
            <li key={row.check_id} className={`${styles.row} ${styles[state]}`}>
              {state === "running" && <Loader2 size={20} className={styles.spin} aria-hidden="true" />}
              {state === "passed" && <CheckCircle2 size={20} aria-hidden="true" />}
              {state === "failed" && <XCircle size={20} aria-hidden="true" />}
              {state === "skipped" && <MinusCircle size={20} aria-hidden="true" />}
              <span className={styles.text}>
                <strong>{row.label}</strong>
                <span>
                  {state === "running" ? "Checking…" : state === "passed" ? "Passed" : state === "failed" ? "Failed" : "Skipped"}
                  {result && row.detail ? ` · ${row.detail}` : ""}
                </span>
              </span>
            </li>
          );
        })}
      </ul>
      {explain && result && !result.passed && (
        <p className={styles.explain} role="alert" data-check={firstFailure}>
          {plainFailure(result)}
        </p>
      )}
      {job?.state === "error" && (
        <p className={styles.explain} role="alert">
          {job.error ?? "The test could not be completed."}
        </p>
      )}
    </div>
  );
}
