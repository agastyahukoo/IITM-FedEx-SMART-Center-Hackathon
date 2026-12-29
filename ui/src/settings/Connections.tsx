import { Globe, Search } from "lucide-react";
import { useEffect, useState } from "react";
import { ModelLogo } from "../components/ModelLogo";
import { Notice } from "../components/Notice";
import { Spinner } from "../components/Spinner";
import { Toggle } from "../components/Toggle";
import { modelsApi, problemText } from "../models/api";
import { serviceOf } from "../models/services";
import type { Connection, Connections as Found } from "../models/types";
import { moment } from "../review/text";
import styles from "./Settings.module.css";

function Icon({ connection: c }: { connection: Connection }) {
  const service = serviceOf(c.connection_id);
  if (service) return <ModelLogo family={service.vendor} size={34} />;
  const Mark = c.connection_id === "model_search" ? Search : Globe;
  return (
    <span className={styles.icon}>
      <Mark size={17} aria-hidden="true" />
    </span>
  );
}

function Row({ connection: c, busy, onAllow }: { connection: Connection; busy: boolean; onAllow: (allowed: boolean) => void }) {
  const unfinished = c.needs_key && !c.key_hint;
  return (
    <li>
      <Icon connection={c} />
      <div>
        <h3>{c.label}</h3>
        <p>{c.purpose}</p>
        <dl>
          <div>
            <dt>Contacts</dt>
            <dd>
              {c.hosts.map((host) => (
                <code key={host}>{host}</code>
              ))}
            </dd>
          </div>
          <div>
            <dt>Sends</dt>
            <dd>{c.sends}</dd>
          </div>
          {c.needs_key && !c.blocked && (
            <div>
              <dt>Key</dt>
              <dd>{c.key_hint ? <>Saved, ending in <code>{c.key_hint}</code></> : <a href="#/models">Add one under Models, Online</a>}</dd>
            </div>
          )}
        </dl>
        {c.blocked && <p className="faint">{c.blocked}</p>}
      </div>
      <Toggle checked={c.allowed} onChange={onAllow} label={`Allow ${c.label}`} disabled={busy || Boolean(c.blocked) || (unfinished && !c.allowed)} />
    </li>
  );
}

export function Connections() {
  const [found, setFound] = useState<Found | null>(null);
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    void modelsApi
      .connections()
      .then(setFound)
      .catch((error: unknown) => setProblem(problemText(error, "The connections could not be loaded.")));
  }, []);
  const allow = async (id: string, allowed: boolean) => {
    setBusy(true);
    setProblem("");
    try {
      setFound(await modelsApi.allow(id, allowed));
    } catch (error) {
      setProblem(problemText(error));
    } finally {
      setBusy(false);
    }
  };
  return (
    <section aria-labelledby="connections-title">
      <h2 id="connections-title">Connections</h2>
      <p className="muted">The outside services that Tracer may contact for models. A service that is off is never contacted. Your data sources are set up separately and are only read.</p>
      {problem && <Notice kind="error" title="That did not work">{problem}</Notice>}
      {!found && !problem && <Spinner label="Loading connections" />}
      {found && (
        <>
          <ul className={styles.connections} aria-label="Allowed connections">
            {found.connections.map((c) => (
              <Row key={c.connection_id} connection={c} busy={busy} onAllow={(allowed) => void allow(c.connection_id, allowed)} />
            ))}
          </ul>
          {found.events.length > 0 && (
            <>
              <h3>Recent changes</h3>
              <ul className={styles.events}>
                {found.events.slice(0, 8).map((event, n) => (
                  <li key={n}>
                    <time dateTime={event.at ?? undefined}>{event.at ? `${moment(event.at)} UTC` : ""}</time>
                    <span>
                      {event.label}: {event.action} by {event.actor}
                    </span>
                  </li>
                ))}
              </ul>
            </>
          )}
        </>
      )}
    </section>
  );
}
