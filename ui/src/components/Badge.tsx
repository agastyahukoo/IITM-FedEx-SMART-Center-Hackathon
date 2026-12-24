import type { ReactNode } from "react";
import styles from "./Badge.module.css";

type Tone = "neutral" | "blue" | "green" | "amber" | "red";

export function Badge({ tone = "neutral", icon, children }: { tone?: Tone; icon?: ReactNode; children: ReactNode }) {
  return (
    <span className={`${styles.badge} ${styles[tone]}`}>
      {icon}
      {children}
    </span>
  );
}
