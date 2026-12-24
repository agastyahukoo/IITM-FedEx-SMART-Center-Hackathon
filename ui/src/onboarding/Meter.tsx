import styles from "./Steps.module.css";

interface Props {
  label: string;
  value: number;
  max: number;
  text: string;
  tone?: "ok" | "short";
}

export function Meter({ label, value, max, text, tone = "ok" }: Props) {
  const percent = max > 0 ? Math.min(100, Math.max(0, (value / max) * 100)) : 0;
  return (
    <div className={styles.meter}>
      <span className={styles.meterHead}>
        <strong>{label}</strong>
        <span>{text}</span>
      </span>
      <span
        className={styles.meterTrack}
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={Math.round(max * 10) / 10}
        aria-valuenow={Math.round(value * 10) / 10}
        aria-valuetext={text}
      >
        <span className={`${styles.meterFill} ${tone === "short" ? styles.meterShort : ""}`} style={{ width: `${percent}%` }} />
      </span>
    </div>
  );
}
