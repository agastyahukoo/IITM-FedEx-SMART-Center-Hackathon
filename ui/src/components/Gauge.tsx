import styles from "./Gauge.module.css";

export function Gauge({ label, value, max, text, short = false }: { label: string; value: number; max: number; text: string; short?: boolean }) {
  const percent = max > 0 ? Math.min(100, Math.max(0, (value / max) * 100)) : 0;
  return (
    <div className={styles.gauge}>
      <span className={styles.head}>
        <strong>{label}</strong>
        <span>{text}</span>
      </span>
      <span
        className={styles.track}
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={Math.round(max * 10) / 10}
        aria-valuenow={Math.round(value * 10) / 10}
        aria-valuetext={text}
      >
        <span className={short ? styles.short : undefined} style={{ width: `${percent}%` }} />
      </span>
    </div>
  );
}
