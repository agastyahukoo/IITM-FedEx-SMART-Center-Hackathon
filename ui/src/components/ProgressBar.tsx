import * as Progress from "@radix-ui/react-progress";
import styles from "./ProgressBar.module.css";

export function ProgressBar({ percent, label, tone = "blue" }: { percent: number; label: string; tone?: "blue" | "green" }) {
  const value = Math.max(0, Math.min(100, percent));
  return (
    <Progress.Root className={styles.root} value={value} aria-label={label}>
      <Progress.Indicator className={`${styles.bar} ${styles[tone]}`} style={{ transform: `translateX(-${100 - value}%)` }} />
    </Progress.Root>
  );
}
