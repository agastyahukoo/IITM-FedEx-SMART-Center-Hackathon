import { useEffect, useRef, useState } from "react";
import { call, isActive, type IncidentPage, type IncidentRow } from "../api";
import { rowStatus } from "../inbox/status";
import { notice } from "../window/notices";

const MOST = 8;
const EVERY = 10_000;
const WHILE_RUNNING = 2000;

const going = (row: IncidentRow) => isActive(row.status) || row.status === "running";

/** Tells a person who is elsewhere that an investigation they were waiting for has ended. */
function tellFinished(before: IncidentRow[], after: IncidentRow[]): void {
  const waited = new Set(before.filter(going).map((row) => row.incident_id));
  for (const row of after) {
    if (!waited.has(row.incident_id) || going(row)) continue;
    const failed = row.status === "failed";
    notice("reports", failed ? "An investigation failed" : "A report is ready", row.headline || row.component || row.asset || row.incident_id, "/incidents/" + row.incident_id);
  }
}

/** The newest incidents by the name their page has, so that moving between them needs no trip back to the list. */
export function RecentIncidents({ open }: { open: string | null }) {
  const [rows, setRows] = useState<IncidentRow[]>([]);
  const held = useRef<IncidentRow[]>([]);
  useEffect(() => {
    let live = true;
    let timer: number;
    const load = async () => {
      const page = await call<IncidentPage>(`/incidents/page?${new URLSearchParams({ view: "all", search: "", limit: String(MOST) })}`).catch(() => null);
      if (!live) return;
      if (page) {
        tellFinished(held.current, page.items);
        held.current = page.items;
        setRows(page.items.slice(0, MOST));
      }
      timer = window.setTimeout(() => void load(), page?.items.some(going) ? WHILE_RUNNING : EVERY);
    };
    void load();
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [open]);
  if (!rows.length) return null;
  return (
    <nav className="recent" aria-label="Recent incidents">
      <h2>Recent</h2>
      {rows.map((row) => {
        const name = row.component || row.asset || row.incident_id;
        return (
          <a key={row.incident_id} href={"#/incidents/" + row.incident_id} title={[row.headline, rowStatus(row).label].filter(Boolean).join("\n")} aria-current={row.incident_id === open ? "page" : undefined}>
            {name}
          </a>
        );
      })}
    </nav>
  );
}
