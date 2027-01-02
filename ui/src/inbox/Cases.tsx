import { ArrowRight, Search } from "lucide-react";
import { useEffect, useState } from "react";
import { call, type Bundle } from "../api";
import { Spinner } from "../components/Spinner";
import { asTitle, pretty } from "../review/text";

export function Cases({ open }: { open: (id: string) => void }) {
  const [bundles, setBundles] = useState<Bundle[] | null>(null);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const empty = !bundles?.length;
  useEffect(() => {
    const load = () =>
      call<Bundle[]>("/bundles")
        .then((found) => {
          setBundles(found);
          setError("");
        })
        .catch(() => empty && setError("The recorded cases could not be loaded. Reload the page to try again."));
    void load();
    const timer = setInterval(() => document.visibilityState === "visible" && void load(), 5000);
    return () => clearInterval(timer);
  }, [empty]);
  const run = async (handle: string) => {
    setBusy(handle);
    setError("");
    try {
      open((await call<{ incident_id: string }>(`/bundles/${handle}/runs`, { method: "POST" })).incident_id);
    } catch {
      setBusy("");
      setError("This case could not be started. Check its manifest and source mapping.");
    }
  };
  const words = query.trim().toLowerCase();
  const shown = (bundles ?? []).filter((b) =>
    [asTitle(b.label), b.label, b.alert_asset, b.alert_rule, b.environment].join(" ").toLowerCase().includes(words),
  );
  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Recorded cases</h1>
          <p>Saved evidence from past failures. Start one to watch a full investigation.</p>
        </div>
        <label className="search">
          <Search size={16} aria-hidden="true" />
          <input type="search" aria-label="Search cases" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search case, asset or rule" />
        </label>
      </div>
      {error && <p role="alert" className="callout">{error}</p>}
      {!bundles && !error && <Spinner label="Loading recorded cases" />}
      {bundles && !shown.length && (
        <div className="blank">
          <h2>{bundles.length ? "No case matches this search" : "No recorded cases"}</h2>
          <p>{bundles.length ? "Try an asset name or an alert rule." : "Put a case folder in the imports directory, and it appears here."}</p>
        </div>
      )}
      {shown.length > 0 && (
        <ul className="cases">
          {shown.map((b) => (
            <li key={b.bundle_handle}>
              <div>
                <strong>{asTitle(b.label)}</strong>
                <small>{b.alert_asset ?? "No primary alert"}</small>
              </div>
              <span>{b.alert_rule ? pretty(b.alert_rule) : "Unknown rule"}</span>
              <button className="btn small" disabled={!!busy || !b.alert_asset} aria-label={`Investigate ${asTitle(b.label)}`} onClick={() => void run(b.bundle_handle)}>
                {busy === b.bundle_handle ? "Starting…" : "Investigate"}
                <ArrowRight size={14} aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
