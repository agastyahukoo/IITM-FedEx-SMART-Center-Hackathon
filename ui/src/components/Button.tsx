import { Loader2 } from "lucide-react";
import type { ButtonHTMLAttributes, ReactNode } from "react";

type Variant = "primary" | "secondary" | "ghost" | "danger";

interface Props extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  busy?: boolean;
  icon?: ReactNode;
  size?: "md" | "sm";
}

export function Button({ variant = "secondary", busy = false, icon, size = "md", children, disabled, className, ...rest }: Props) {
  const classes = ["btn", variant === "secondary" ? "" : variant, size === "sm" ? "small" : "", className ?? ""].join(" ");
  return (
    <button {...rest} type={rest.type ?? "button"} className={classes} disabled={disabled || busy} aria-busy={busy || undefined}>
      {busy ? <Loader2 size={16} className="spin" aria-hidden="true" /> : icon}
      {children}
    </button>
  );
}
