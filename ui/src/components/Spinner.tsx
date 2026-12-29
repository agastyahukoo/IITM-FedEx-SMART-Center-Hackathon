import { Loader2 } from "lucide-react";

export function Spinner({ label, size = 18 }: { label?: string; size?: number }) {
  return (
    <span className="spinner" role="status">
      <Loader2 size={size} className="spin" aria-hidden="true" />
      <span className={label ? undefined : "unseen"}>{label ?? "Loading"}</span>
    </span>
  );
}
