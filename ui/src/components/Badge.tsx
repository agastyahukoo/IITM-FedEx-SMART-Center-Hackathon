import type { ReactNode } from "react";

type Tone = "neutral" | "blue" | "green" | "amber" | "red";

const TONE: Record<Tone, string> = { neutral: "", blue: "accent", green: "good", amber: "warn", red: "bad" };

export function Badge({ tone = "neutral", icon, children }: { tone?: Tone; icon?: ReactNode; children: ReactNode }) {
  return (
    <span className={`tag ${TONE[tone]}`}>
      {icon}
      {children}
    </span>
  );
}
