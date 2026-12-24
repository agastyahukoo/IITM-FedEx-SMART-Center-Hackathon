import { Loader2 } from "lucide-react";
import styles from "./Spinner.module.css";

export function Spinner({ label, size = 20 }: { label?: string; size?: number }) {
  return (
    <span className={styles.wrap} role="status">
      <Loader2 size={size} className={styles.spin} aria-hidden="true" />
      {label ? <span>{label}</span> : <span className={styles.hidden}>Loading</span>}
    </span>
  );
}
