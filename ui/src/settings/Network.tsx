import { Globe, Plus, Search, X } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Button } from "../components/Button";
import { ModelLogo } from "../components/ModelLogo";
import { Notice } from "../components/Notice";
import { Spinner } from "../components/Spinner";
import { Toggle } from "../components/Toggle";
import { modelsApi, problemText } from "../models/api";
import { serviceOf } from "../models/services";
import type { Connection, Connections, Network as Allowed } from "../models/types";
import { moment } from "../review/text";
import styles from "./Settings.module.css";

function Service({ connection: c, busy, onAllow }: { connection: Connection; busy: boolean; onAllow: (allowed: boolean) => void }) {
  const service = serviceOf(c.connection_id);
  const Mark = c.connection_id === "model_search" ? Search : Globe;
  const keyless = c.needs_key && !c.key_hint;
  return (
    <li>
      {service ? (
        <ModelLogo family={service.vendor} size={34} />
      ) : (
        <span className={styles.icon}>
          <Mark size={17} aria-hidden="true" />
        </span>
      )}
      <div>
        <h3>{c.connection_id === "anthropic" ? "Claude API" : c.label}</h3>
        <p>{c.blocked ?? `Sends: ${c.sends.charAt(0).toLowerCase()}${c.sends.slice(1)}`}</p>
        <p className={styles.hosts}>
          {c.hosts.map((host) => (
            <code key={host}>{host}</code>
          ))}
          {keyless && !c.blocked && <a href="#/models">Add a key under Models</a>}
        </p>
      </div>
      <Toggle checked={c.allowed} onChange={onAllow} label={`Allow ${c.label}`} disabled={busy || Boolean(c.blocked) || (keyless && !c.allowed)} />
    </li>
  );
}

function Domains({ found, onChange }: { found: Allowed; onChange: (next: Allowed) => void }) {
  const [domain, setDomain] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const doing = async (work: () => Promise<Allowed>) => {
    setBusy(true);
    setProblem("");
    try {
      onChange(await work());
      return true;
    } catch (error) {
      setProblem(problemText(error));
      return false;
    } finally {
      setBusy(false);
    }
  };
  const add = async (event: FormEvent) => {
    event.preventDefault();
    if (await doing(() => modelsApi.allowDomain(domain.trim(), note.trim()))) {
      setDomain("");
      setNote("");
    }
  };
  return (
    <section aria-labelledby="domains-title">
      <h2 id="domains-title">Allowed domains</h2>
      <p className="muted">Your own model servers and notifications outside this network may use these domains. Everything else is refused.</p>
      {found.domains.length > 0 && (
        <ul className={styles.rows} aria-label="Allowed domains">
          {found.domains.map((d) => (
            <li key={d.domain}>
              <code>{d.domain}</code>
              <span>{[d.note, d.fixed ? null : `added by ${d.added_by}`].filter(Boolean).join(" · ")}</span>
              {found.editable && !d.fixed && (
                <button type="button" className="icon-btn" aria-label={`Stop allowing ${d.domain}`} disabled={busy} onClick={() => void doing(() => modelsApi.stopDomain(d.domain))}>
                  <X size={15} aria-hidden="true" />
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {problem && (
        <p className="callout" role="alert">
          {problem}
        </p>
      )}
      {found.editable ? (
        <form className={styles.inline} onSubmit={(event) => void add(event)}>
          <label className="field">
            Domain
            <input value={domain} onChange={(event) => setDomain(event.target.value)} placeholder="models.example.com or *.example.com" autoComplete="off" spellCheck={false} required />
          </label>
          <label className="field">
            Note
            <input value={note} onChange={(event) => setNote(event.target.value)} placeholder="Optional" maxLength={200} />
          </label>
          <Button type="submit" busy={busy} icon={<Plus size={15} aria-hidden="true" />} disabled={!domain.trim()}>
            Allow
          </Button>
        </form>
      ) : (
        <p className="faint">This list is set in the configuration of this installation.</p>
      )}
    </section>
  );
}

export function Network() {
  const [services, setServices] = useState<Connections | null>(null);
  const [allowed, setAllowed] = useState<Allowed | null>(null);
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    void Promise.all([modelsApi.connections().then(setServices), modelsApi.network().then(setAllowed)]).catch((error: unknown) => setProblem(problemText(error, "The network settings could not be loaded.")));
  }, []);
  const allow = async (id: string, next: boolean) => {
    setBusy(true);
    setProblem("");
    try {
      setServices(await modelsApi.allow(id, next));
    } catch (error) {
      setProblem(problemText(error));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      {problem && <Notice kind="error" title="That did not work">{problem}</Notice>}
      {!allowed && !services && !problem && <Spinner label="Loading network settings" />}
      {allowed?.offline && <Notice kind="offline" title="Offline mode">Nothing on the internet is contacted, whatever is allowed below.</Notice>}
      {services && (
        <section aria-labelledby="services-title">
          <h2 id="services-title">Services</h2>
          <p className="muted">A service that is off is never contacted. Your data sources are set up separately and are only read.</p>
          <ul className={styles.connections} aria-label="Allowed services">
            {services.connections.map((c) => (
              <Service key={c.connection_id} connection={c} busy={busy} onAllow={(next) => void allow(c.connection_id, next)} />
            ))}
          </ul>
        </section>
      )}
      {allowed && <Domains found={allowed} onChange={setAllowed} />}
      {services && services.events.length > 0 && (
        <details>
          <summary>Recent changes</summary>
          <ul className={styles.events}>
            {services.events.slice(0, 12).map((event, n) => (
              <li key={n}>
                <time dateTime={event.at ?? undefined}>{event.at ? `${moment(event.at)} UTC` : ""}</time>
                <span>
                  {event.label}: {event.action} by {event.actor}
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}
