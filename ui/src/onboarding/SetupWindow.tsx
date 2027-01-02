import { Check } from "lucide-react";
import type { ReactNode } from "react";
import { Mark, TeamLogo } from "../components/TeamLogo";
import { STAGES, type Stage } from "./plan";
import styles from "./SetupWindow.module.css";

/** The window Tracer opens with: first start, setup and sign-in. The main app follows after it. */
export function SetupWindow({ stage, children }: { stage?: Stage; children: ReactNode }) {
  const at = stage ? STAGES.indexOf(stage) : -1;
  return (
    <div className={styles.screen} data-side="setup">
      <div className={styles.window}>
        <header data-drag>
          <span className={styles.brand}>
            <Mark size={22} />
            Tracer
          </span>
          {stage && (
            <ol aria-label="Setup progress">
              {STAGES.map((label, n) => (
                <li key={label} aria-current={n === at ? "step" : undefined} data-done={n < at || undefined}>
                  {n < at && <Check size={13} aria-hidden="true" />}
                  {label}
                  {n < at && <span className="unseen"> (completed)</span>}
                </li>
              ))}
            </ol>
          )}
        </header>
        <main>{children}</main>
      </div>
      <footer className={styles.maker}>
        <TeamLogo height={30} />
        <span>Built by DesignBuildFly at MPSTME</span>
      </footer>
    </div>
  );
}
