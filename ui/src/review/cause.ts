import type { Pack } from "../api";

export function behindCause(diagnosis: Pick<Pack["diagnosis"], "causal_links" | "root_cause_statement">): string[] {
  const { causal_links: links, root_cause_statement: cause } = diagnosis;
  const told = links.filter((link) => cause.includes(link.statement));
  return [...new Set((told.length ? told : links).flatMap((link) => link.supporting_ids))];
}
