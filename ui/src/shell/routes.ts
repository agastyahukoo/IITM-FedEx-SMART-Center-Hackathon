export const SECTIONS = [
  { id: "overview", label: "Overview" },
  { id: "code", label: "Code" },
  { id: "checks", label: "Risks & checks" },
  { id: "impact", label: "Impact" },
  { id: "timeline", label: "Timeline" },
  { id: "hypotheses", label: "Hypotheses" },
  { id: "evidence", label: "Evidence" },
  { id: "usage", label: "AI & activity" },
] as const;

export type Section = (typeof SECTIONS)[number]["id"];

export const GROUPS: { label: string; sections: readonly Section[] }[] = [
  { label: "Overview", sections: ["overview"] },
  { label: "Change", sections: ["code", "checks"] },
  { label: "Investigation", sections: ["evidence", "timeline", "hypotheses"] },
  { label: "Impact", sections: ["impact"] },
  { label: "AI & activity", sections: ["usage"] },
];

export const sectionLabel = (section: Section) => SECTIONS.find((s) => s.id === section)?.label ?? section;

export function incidentAt(route: string): { id: string; section: Section } | null {
  const found = /^\/incidents\/([\w-]+)(?:\/([a-z]+))?$/.exec(route);
  if (!found?.[1]) return null;
  const asked = found[2] === "steps" ? "usage" : found[2];
  return { id: found[1], section: SECTIONS.find((s) => s.id === asked)?.id ?? "overview" };
}

export const sectionPath = (id: string, section: Section) => `#/incidents/${id}${section === "overview" ? "" : `/${section}`}`;

export function startToken(route: string): string | null {
  return /^\/start\/([A-Za-z0-9_-]{20,200})$/.exec(route)?.[1] ?? null;
}
