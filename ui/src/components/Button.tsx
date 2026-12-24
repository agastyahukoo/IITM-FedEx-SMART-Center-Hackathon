import { Loader2 } from "lucide-react";
import type { ButtonHTMLAttributes, ReactNode } from "react";
import styles from "./Button.module.css";

type Variant = "primary" | "secondary" | "ghost" | "danger";

interface Props extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  busy?: boolean;
  icon?: ReactNode;
  size?: "md" | "sm";
}

export function Button({ variant = "secondary", busy = false, icon, size = "md", children, disabled, className, ...rest }: Props) {
  const classes = [styles.button, styles[variant], size === "sm" ? styles.small : "", className ?? ""].join(" ");
  return (
    <button {...rest} type={rest.type ?? "button"} className={classes} disabled={disabled || busy} aria-busy={busy || undefined}>
      {busy ? <Loader2 size={16} className={styles.spin} aria-hidden="true" /> : icon}
      {children}
    </button>
  );
}
