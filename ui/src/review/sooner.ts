import type { Prevention as Found } from "../api";

function span(minutes: number): string {
  if (minutes < 90) return `${Math.round(minutes)} minute${Math.round(minutes) === 1 ? "" : "s"}`;
  const hours = minutes / 60;
  return hours < 36 ? `${Math.round(hours)} hours` : `${Math.round(hours / 24)} days`;
}

export const sooner = (p: Found) => `One check would have caught this ${span(p.lead_minutes)} before ${p.before}`;
