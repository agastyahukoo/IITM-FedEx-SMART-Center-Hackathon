import { KeyRound, Trash2 } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { call } from "../api";
import { Button } from "../components/Button";
import { ModelLogo } from "../components/ModelLogo";
import { Notice } from "../components/Notice";
import { problemText } from "../models/api";
import { Command } from "../models/Command";
import { formatDate } from "../models/format";
import styles from "./Settings.module.css";

interface Token {
  token_id: string;
  label: string;
  created_at: string;
  expires_at: string;
  last_seen_at: string | null;
}

interface Tokens {
  tokens: Token[];
  token?: string;
}

const TERM = [30, 90, 365];

export function commandsFor(address: string, token: string): { name: string; logo: string; lines: string[] }[] {
  return [
    { name: "Claude Code", logo: "claudecode", lines: [`claude mcp add --transport http tracer ${address} --header "Authorization: Bearer ${token}"`] },
    { name: "Codex", logo: "codex", lines: [`export TRACER_TOKEN=${token}`, `codex mcp add tracer --url ${address} --bearer-token-env-var TRACER_TOKEN`] },
  ];
}

export function Tools() {
  const [found, setFound] = useState<Tokens>({ tokens: [] });
  const [label, setLabel] = useState("");
  const [days, setDays] = useState(90);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    void call<Tokens>("/tokens")
      .then(setFound)
      .catch((error: unknown) => setProblem(problemText(error, "The access tokens could not be loaded.")));
  }, []);
  const doing = async (path: string, init: RequestInit) => {
    setBusy(true);
    setProblem("");
    try {
      setFound(await call<Tokens>(path, init));
      setLabel("");
    } catch (error) {
      setProblem(problemText(error));
    } finally {
      setBusy(false);
    }
  };
  const create = (event: FormEvent) => {
    event.preventDefault();
    void doing("/tokens", { method: "POST", body: JSON.stringify({ label: label.trim(), days }) });
  };
  const address = `${window.location.origin}/api/v1/mcp`;
  return (
    <section aria-labelledby="tools-title">
      <h2 id="tools-title">Connected tools</h2>
      <p className="muted">Claude Code, Codex and other MCP clients can read your incidents and their evidence while you work on the fix. They cannot change or approve anything.</p>
      {problem && <Notice kind="error" title="That did not work">{problem}</Notice>}
      {found.token && (
        <Notice title="Run one of these in your project" below={
          <div className={styles.commands}>
            {commandsFor(address, found.token).map((tool) => (
              <div key={tool.name}>
                <strong>
                  <ModelLogo family={tool.logo} size={22} /> {tool.name}
                </strong>
                {tool.lines.map((line) => (
                  <Command key={line} text={line} />
                ))}
              </div>
            ))}
          </div>
        }>
          The token in them is shown once. Treat it like a password.
        </Notice>
      )}
      {found.tokens.length > 0 && (
        <ul className={styles.rows} aria-label="Access tokens">
          {found.tokens.map((t) => (
            <li key={t.token_id}>
              <strong>{t.label}</strong>
              <span>
                Until {formatDate(t.expires_at)} · {t.last_seen_at && t.last_seen_at.slice(0, 16) !== t.created_at.slice(0, 16) ? `last used ${formatDate(t.last_seen_at)}` : "not used yet"}
              </span>
              <button type="button" className="icon-btn" aria-label={`Remove ${t.label}`} disabled={busy} onClick={() => void doing(`/tokens/${t.token_id}`, { method: "DELETE" })}>
                <Trash2 size={15} aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      )}
      <form className={styles.inline} onSubmit={create}>
        <label className="field">
          Name
          <input value={label} onChange={(event) => setLabel(event.target.value)} placeholder="Claude Code on my laptop" maxLength={60} required />
        </label>
        <label className="field">
          Valid for
          <select value={days} onChange={(event) => setDays(Number(event.target.value))}>
            {TERM.map((d) => (
              <option key={d} value={d}>
                {d} days
              </option>
            ))}
          </select>
        </label>
        <Button type="submit" variant="primary" busy={busy} disabled={!label.trim()} icon={<KeyRound size={15} aria-hidden="true" />}>
          Create access
        </Button>
      </form>
    </section>
  );
}
