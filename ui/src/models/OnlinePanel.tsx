import { CheckCircle2, ExternalLink, FlaskConical, KeyRound, Power, Unplug } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { ModelLogo } from "../components/ModelLogo";
import { Notice } from "../components/Notice";
import { Spinner } from "../components/Spinner";
import { modelsApi, problemText } from "./api";
import { familyOf } from "./format";
import { serviceOf } from "./services";
import type { Connection, OnlineModel } from "./types";
import list from "./ModelRow.module.css";
import styles from "./OnlinePanel.module.css";

const SHOWN = 25;

export interface Online {
  name: string;
  display: string;
  provider: string;
}

interface Props {
  connections: Connection[] | null;
  readOnly: boolean;
  busyName: string | null;
  version: number;
  onChange: (connections: Connection[]) => void;
  onTest: (model: Online) => void;
  onActivate: (model: Online) => void;
}

const ready = (c: Connection) => c.allowed && Boolean(c.key_hint) && !c.blocked;

function Connect({ service, readOnly, onChange }: { service: Connection; readOnly: boolean; onChange: Props["onChange"] }) {
  const [key, setKey] = useState("");
  const [agreed, setAgreed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const host = service.hosts[0];
  const connect = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setProblem("");
    try {
      if (key.trim()) await modelsApi.saveKey(service.connection_id, key.trim());
      onChange((await modelsApi.allow(service.connection_id, true)).connections);
      setKey("");
    } catch (error) {
      setProblem(problemText(error, "The key could not be saved."));
    } finally {
      setBusy(false);
    }
  };
  if (service.blocked) return <Notice kind="locked" title="Not available here">{service.blocked}</Notice>;
  return (
    <form className={styles.connect} onSubmit={(event) => void connect(event)}>
      <label className="field">
        API key
        <input
          type="password"
          value={key}
          onChange={(event) => setKey(event.target.value)}
          placeholder={service.key_hint ? `Saved key ending in ${service.key_hint}` : "Paste your key"}
          autoComplete="off"
          spellCheck={false}
          required={!service.key_hint}
          disabled={readOnly}
        />
      </label>
      <p className={styles.hint}>
        The key is encrypted on this computer and never shown again.{" "}
        {service.key_url && (
          <a href={service.key_url} target="_blank" rel="noreferrer">
            Get a key <ExternalLink size={12} aria-hidden="true" />
          </a>
        )}
      </p>
      <label className={styles.agree}>
        <input type="checkbox" checked={agreed} onChange={(event) => setAgreed(event.target.checked)} disabled={readOnly} />
        <span>
          Allow Tracer to send masked evidence and findings of new investigations to <code>{host}</code>. {serviceOf(service.connection_id)?.company} bills your account for the use.
        </span>
      </label>
      {problem && (
        <p className="callout" role="alert">
          {problem}
        </p>
      )}
      <div className="actions">
        <Button type="submit" variant="primary" busy={busy} disabled={readOnly || !agreed || (!key.trim() && !service.key_hint)} icon={<KeyRound size={15} aria-hidden="true" />}>
          Connect
        </Button>
      </div>
    </form>
  );
}

function Models({ service, readOnly, busyName, version, onTest, onActivate }: { service: Connection } & Pick<Props, "readOnly" | "busyName" | "version" | "onTest" | "onActivate">) {
  const [models, setModels] = useState<OnlineModel[] | null>(null);
  const [problem, setProblem] = useState("");
  const [query, setQuery] = useState("");
  const load = useCallback(() => {
    setProblem("");
    void modelsApi
      .online(service.connection_id)
      .then((found) => setModels(found.models))
      .catch((error: unknown) => setProblem(problemText(error, "The list of models could not be loaded.")));
  }, [service.connection_id]);
  useEffect(load, [load, version]);
  if (problem)
    return (
      <Notice kind="error" title={`${service.label} did not answer as expected`} action={<Button size="sm" onClick={load}>Try again</Button>}>
        {problem}
      </Notice>
    );
  if (!models) return <Spinner label="Loading models" />;
  const matching = models.filter((m) => `${m.name} ${m.display}`.toLowerCase().includes(query.trim().toLowerCase()));
  return (
    <>
      <div className={styles.find}>
        <h3>
          Models <small>{models.length}</small>
        </h3>
        {models.length > 6 && <input aria-label="Filter models" placeholder="Filter models" value={query} onChange={(event) => setQuery(event.target.value)} />}
      </div>
      <div className={list.list}>
        {matching.slice(0, SHOWN).map((model) => (
          <article key={model.name} className={list.row} aria-label={model.display}>
            <ModelLogo family={familyOf(model.name)} vendor={serviceOf(model.provider)?.vendor} size={32} />
            <div className={list.title}>
              <h3>{model.display}</h3>
              {model.display !== model.name && <span>{model.name}</span>}
            </div>
            <div className={list.marks}>
              {model.active && <Badge tone="green">Active</Badge>}
              {model.verification && (
                <span className={`fit ${model.verification.passed ? "gpu" : "wont_fit"}`}>
                  <CheckCircle2 size={14} aria-hidden="true" />
                  {model.verification.passed ? "Verified" : "Failed the test"}
                </span>
              )}
            </div>
            {!readOnly && !model.active && (
              <div className={list.action}>
                {model.verification?.passed ? (
                  <Button size="sm" variant="primary" icon={<Power size={15} aria-hidden="true" />} busy={busyName === model.name} onClick={() => onActivate(model)}>
                    Set active
                  </Button>
                ) : (
                  <Button size="sm" icon={<FlaskConical size={15} aria-hidden="true" />} onClick={() => onTest(model)}>
                    Test model
                  </Button>
                )}
              </div>
            )}
          </article>
        ))}
      </div>
      {matching.length > SHOWN && <p className="muted">{matching.length - SHOWN} more. Type a name to narrow the list.</p>}
      {matching.length === 0 && <p className="muted">No model matches.</p>}
    </>
  );
}

export function OnlinePanel({ connections, readOnly, onChange, ...rest }: Props) {
  const services = (connections ?? []).filter((c) => c.needs_key);
  const [chosen, choose] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const service = services.find((s) => s.connection_id === chosen) ?? services.find(ready) ?? services[0];
  if (!connections) return <Spinner label="Loading services" />;
  if (!service) return <Notice kind="locked" title="Online models are not part of this installation" />;
  const disconnect = async () => {
    setBusy(true);
    try {
      await modelsApi.allow(service.connection_id, false);
      onChange((await modelsApi.forgetKey(service.connection_id)).connections);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className={styles.split}>
      <ul className={styles.services} aria-label="Online services">
        {services.map((s) => (
          <li key={s.connection_id}>
            <button type="button" aria-pressed={s === service} onClick={() => choose(s.connection_id)}>
              <ModelLogo family={serviceOf(s.connection_id)?.vendor ?? s.label} size={34} />
              <span>
                <strong>{s.label}</strong>
                <small>{ready(s) ? "Connected" : "Not connected"}</small>
              </span>
              {ready(s) && <i aria-hidden="true" />}
            </button>
          </li>
        ))}
      </ul>
      <section key={service.connection_id} className={styles.service} aria-label={service.label}>
        <header>
          <ModelLogo family={serviceOf(service.connection_id)?.vendor ?? service.label} size={46} />
          <div>
            <h2>{service.label}</h2>
            <p>{service.purpose}</p>
          </div>
          {ready(service) && !readOnly && (
            <Button size="sm" icon={<Unplug size={15} aria-hidden="true" />} busy={busy} onClick={() => void disconnect()}>
              Disconnect
            </Button>
          )}
        </header>
        {ready(service) ? (
          <>
            <p className={styles.hint}>
              Connected to <code>{service.hosts[0]}</code> with the key ending in <code>{service.key_hint}</code>.
            </p>
            <Models service={service} readOnly={readOnly} {...rest} />
          </>
        ) : (
          <Connect service={service} readOnly={readOnly} onChange={onChange} />
        )}
      </section>
    </div>
  );
}
