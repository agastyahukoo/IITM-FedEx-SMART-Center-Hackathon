import { Check } from "lucide-react";
import { STEPS } from "./plan";
import styles from "./Stepper.module.css";

export function Stepper({ current }: { current: number }) {
  return (
    <nav aria-label="Setup progress" className={styles.nav}>
      <p className={styles.compact}>
        Step {current} of {STEPS.length} · {STEPS[current - 1]}
      </p>
      <ol className={styles.list}>
        {STEPS.map((label, index) => {
          const number = index + 1;
          const state = number < current ? "done" : number === current ? "current" : "todo";
          return (
            <li key={label} className={`${styles.item} ${styles[state]}`} aria-current={state === "current" ? "step" : undefined}>
              <span className={styles.dot}>{state === "done" ? <Check size={14} aria-hidden="true" /> : number}</span>
              <span className={styles.label}>
                {label}
                {state === "done" && <span className={styles.hidden}> (completed)</span>}
              </span>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
