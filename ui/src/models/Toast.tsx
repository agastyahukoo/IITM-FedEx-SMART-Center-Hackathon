import { CheckCircle2, X } from "lucide-react";
import { useEffect } from "react";
import styles from "./Toast.module.css";

export function Toast({ message, onDismiss }: { message: string | null; onDismiss: () => void }) {
  useEffect(() => {
    if (!message) return;
    const timer = setTimeout(onDismiss, 6000);
    return () => clearTimeout(timer);
  }, [message, onDismiss]);
  return (
    <div className={styles.region} role="status" aria-live="polite">
      {message && (
        <div className={styles.toast}>
          <CheckCircle2 size={18} aria-hidden="true" />
          <span>{message}</span>
          <button type="button" onClick={onDismiss} aria-label="Dismiss message">
            <X size={16} aria-hidden="true" />
          </button>
        </div>
      )}
    </div>
  );
}
