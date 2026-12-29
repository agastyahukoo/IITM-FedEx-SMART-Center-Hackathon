import { Cpu, XCircle, Zap } from "lucide-react";
import { FIT_LABEL } from "../models/format";
import type { FitVerdict } from "../models/types";

const ICON = { gpu: Zap, cpu: Cpu, wont_fit: XCircle } as const;

export function FitBadge({ verdict }: { verdict: FitVerdict }) {
  const Icon = ICON[verdict];
  return (
    <span className={`fit ${verdict}`}>
      <Icon size={14} aria-hidden="true" />
      {FIT_LABEL[verdict]}
    </span>
  );
}
