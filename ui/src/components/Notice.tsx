import { AlertTriangle, Info, Lock, WifiOff } from "lucide-react";
import type { ReactNode } from "react";
import styles from "./Notice.module.css";

type Kind = "info" | "warning" | "locked" | "offline" | "error";

const ICON = { info: Info, warning: AlertTriangle, locked: Lock, offline: WifiOff, error: AlertTriangle } as const;

export function Notice({ kind = "info", title, children, action }: { kind?: Kind; title?: string; children?: ReactNode; action?: ReactNode }) {
  const Icon = ICON[kind];
  return (
    <div className={`${styles.notice} ${styles[kind]}`} role={kind === "error" ? "alert" : "status"}>
      <Icon size={20} className={styles.icon} aria-hidden="true" />
      <div className={styles.body}>
        {title && <strong>{title}</strong>}
        {children && <span>{children}</span>}
      </div>
      {action}
    </div>
  );
}
