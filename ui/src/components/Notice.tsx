import { AlertTriangle, Info, Lock, WifiOff } from "lucide-react";
import type { ReactNode } from "react";

type Kind = "info" | "warning" | "locked" | "offline" | "error";

const ICON = { info: Info, warning: AlertTriangle, locked: Lock, offline: WifiOff, error: AlertTriangle } as const;

export function Notice({ kind = "info", title, children, action, below }: { kind?: Kind; title?: string; children?: ReactNode; action?: ReactNode; below?: ReactNode }) {
  const Icon = ICON[kind];
  return (
    <div className={`notice ${kind}`} role={kind === "error" ? "alert" : "status"}>
      <Icon size={17} aria-hidden="true" />
      <div>
        {title && <strong>{title}</strong>}
        {children && <span>{children}</span>}
        {below}
      </div>
      {action}
    </div>
  );
}
