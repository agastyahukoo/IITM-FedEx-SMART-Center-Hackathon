import { useState, type ReactNode } from "react";

export type CitesFor = (ids: string[]) => ReactNode;

const SHOWN = 4;

export function Records({ ids, show }: { ids: string[]; show: (id: string) => void }) {
  const [open, setOpen] = useState(false);
  const each = [...new Set(ids)];
  if (open || each.length <= 1) return <Cites ids={ids} show={show} />;
  return (
    <span className="refs">
      <button className="count" aria-label={`Show the ${each.length} records behind this`} onClick={() => setOpen(true)}>
        {each.length} records
      </button>
    </span>
  );
}

export function Cites({ ids, show }: { ids: string[]; show: (id: string) => void }) {
  const [all, setAll] = useState(false);
  const each = [...new Set(ids)];
  if (!each.length) return null;
  const listed = all || each.length <= SHOWN + 1 ? each : each.slice(0, SHOWN);
  const left = each.length - listed.length;
  return (
    <span className="refs">
      {listed.map((id) => (
        <button key={id} aria-label={"Evidence " + id} onClick={() => show(id)}>
          {id}
        </button>
      ))}
      {left > 0 && (
        <button className="more" aria-label={`Show ${left} more records`} onClick={() => setAll(true)}>
          +{left}
        </button>
      )}
    </span>
  );
}
