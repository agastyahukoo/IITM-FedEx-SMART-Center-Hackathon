import * as Dialog from "@radix-ui/react-dialog";
import { CornerDownLeft, Search } from "lucide-react";
import { useEffect, useMemo, useState, type KeyboardEvent, type ReactNode } from "react";
import { call, type IncidentPage, type IncidentRow } from "../api";
import { rowStatus } from "../inbox/status";

export interface Place {
  label: string;
  path: string;
  icon: ReactNode;
  key?: string;
}

interface Found {
  id: string;
  label: string;
  note?: string;
  path: string;
  icon: ReactNode;
}

const MOST = 8;

export function Palette({ open, places, close }: { open: boolean; places: Place[]; close: () => void }) {
  const [words, setWords] = useState("");
  const [incidents, setIncidents] = useState<IncidentRow[]>([]);
  const [at, setAt] = useState(0);
  useEffect(() => {
    if (open) setWords("");
  }, [open]);
  useEffect(() => {
    if (!open) return;
    const stop = new AbortController();
    const wait = window.setTimeout(
      () => {
        void call<IncidentPage>(`/incidents/page?${new URLSearchParams({ view: "all", search: words, limit: String(MOST) })}`, { signal: stop.signal })
          .then((page) => setIncidents(page.items.slice(0, MOST)))
          .catch(() => undefined);
      },
      words ? 120 : 0,
    );
    return () => {
      window.clearTimeout(wait);
      stop.abort();
    };
  }, [open, words]);
  const found = useMemo<Found[]>(() => {
    const wanted = words.trim().toLowerCase();
    return [
      ...places.filter((p) => p.label.toLowerCase().includes(wanted)).map((p) => ({ id: p.path, label: p.label, path: p.path, icon: p.icon })),
      ...incidents.map((row) => ({
        id: row.incident_id,
        label: row.headline || row.component || row.asset || row.incident_id,
        note: rowStatus(row).label,
        path: "/incidents/" + row.incident_id,
        icon: <span className={`sev ${row.severity ?? ""}`}>{row.severity || "–"}</span>,
      })),
    ];
  }, [places, incidents, words]);
  useEffect(() => setAt(0), [words]);
  const go = (path: string) => {
    close();
    window.location.hash = "#" + path;
  };
  const chosen = Math.min(at, found.length - 1);
  const press = (event: KeyboardEvent) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (step && found.length) {
      event.preventDefault();
      setAt((chosen + step + found.length) % found.length);
    } else if (event.key === "Enter" && found[chosen]) {
      event.preventDefault();
      go(found[chosen].path);
    }
  };
  return (
    <Dialog.Root open={open} onOpenChange={(next) => !next && close()}>
      <Dialog.Portal>
        <Dialog.Overlay className="veil" />
        <Dialog.Content className="palette" aria-describedby={undefined} onKeyDown={press}>
          <Dialog.Title className="unseen">Search Tracer</Dialog.Title>
          <label>
            <Search size={17} aria-hidden="true" />
            <input
              autoFocus
              role="combobox"
              aria-expanded="true"
              aria-controls="palette-results"
              aria-activedescendant={found[chosen] ? `palette-${chosen}` : undefined}
              aria-label="Search incidents and pages"
              placeholder="Search incidents and pages"
              value={words}
              onChange={(event) => setWords(event.target.value)}
            />
          </label>
          <ul id="palette-results" role="listbox" aria-label="Results">
            {found.map((item, n) => (
              <li key={item.id} id={`palette-${n}`} role="option" aria-selected={n === chosen} onMouseMove={() => setAt(n)} onClick={() => go(item.path)}>
                {item.icon}
                <span>{item.label}</span>
                {item.note && <small>{item.note}</small>}
                {n === chosen && <CornerDownLeft size={14} aria-hidden="true" />}
              </li>
            ))}
            {!found.length && <li className="none">Nothing matches</li>}
          </ul>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
