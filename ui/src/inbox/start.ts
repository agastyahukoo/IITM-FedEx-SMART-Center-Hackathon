const KEY = "tracer:getting-started";

export type Milestone = "evidence" | "decision" | "hidden";

export function reached(): Set<Milestone> {
  try {
    return new Set(JSON.parse(window.localStorage.getItem(KEY) ?? "[]") as Milestone[]);
  } catch {
    return new Set();
  }
}

export function reach(milestone: Milestone): void {
  const seen = reached();
  if (seen.has(milestone)) return;
  try {
    window.localStorage.setItem(KEY, JSON.stringify([...seen, milestone]));
  } catch {
    return;
  }
}
