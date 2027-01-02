import { Check } from "lucide-react";
import type { ReactNode } from "react";
import { Mark } from "../components/TeamLogo";
import { STAGES, type Stage } from "./plan";
import styles from "./SetupWindow.module.css";

/** Setup and sign-in: one quiet screen with the step at the top. The main app follows after it. */
export function SetupWindow({ stage, children }: { stage?: Stage; children: ReactNode }) {
  const at = stage ? STAGES.indexOf(stage) : -1;
  return (
    <div className={styles.screen} data-side="setup">
      <header>
        {stage ? (
          <ol aria-label="Setup progress">
            {STAGES.map((label, n) => (
              <li key={label} aria-current={n === at ? "step" : undefined} data-done={n < at || undefined}>
                <i aria-hidden="true">{n < at ? <Check size={11} strokeWidth={3} /> : n + 1}</i>
                {label}
                {n < at && <span className="unseen"> (completed)</span>}
              </li>
            ))}
          </ol>
        ) : (
          <span className={styles.mark}>
            <Mark size={34} />
          </span>
        )}
      </header>
      <main>{children}</main>
    </div>
  );
}
