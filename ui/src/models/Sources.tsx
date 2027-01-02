import { Check, ExternalLink, KeyRound, Plus, RefreshCw, Trash2 } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { ApiError } from "../api";
import { Button } from "../components/Button";
import { ModelLogo } from "../components/ModelLogo";
import { Notice } from "../components/Notice";
import { Spinner } from "../components/Spinner";
import { modelsApi, problemText } from "./api";
import { Command } from "./Command";
import { sameTarget, type Flow } from "./flow";
import { familyOf } from "./format";
import { kindOf, serviceOf, type Provider } from "./services";
import type { Agent, Connection, ModelServer, ModelServers, OnlineModel } from "./types";
import type { SourceData } from "./useSources";
import styles from "./Sources.module.css";

const SHOWN = 12;

export const connected = (c: Connection) => c.allowed && Boolean(c.key_hint) && !c.blocked;

/** The models of one service. Use tests a model once, then switches to it. */
export function Choices({ models, flow, locked, vendor }: { models: OnlineModel[]; flow: Flow; locked: boolean; vendor?: string }) {
  const [query, setQuery] = useState("");
  const wanted = query.trim().toLowerCase();
  const matching = models.filter((m) => `${m.name} ${m.display}`.toLowerCase().includes(wanted));
  const failed = flow.work?.phase === "failed" && models.some((m) => sameTarget(flow.work, m)) ? flow.work : null;
  return (
    <div>
      {models.length > SHOWN && <input className={styles.filter} type="search" aria-label="Filter models" placeholder={`Filter ${models.length} models`} value={query} onChange={(event) => setQuery(event.target.value)} />}
      {failed && (
        <Notice kind="error" title={`${failed.target.display} cannot be used`}>
          {failed.problem}
        </Notice>
      )}
      <ul className={styles.choices}>
        {matching.slice(0, SHOWN).map((model) => {
          const busy = sameTarget(flow.work, model) && flow.work?.phase !== "failed";
          return (
            <li key={model.name}>
              <ModelLogo family={familyOf(model.name)} vendor={vendor} size={26} />
              <span>
                {model.display}
                {model.display !== model.name && <small>{model.name}</small>}
              </span>
              {model.active ? (
                <em>In use</em>
              ) : (
                !locked && (
                  <Button size="sm" busy={busy} disabled={flow.work !== null && flow.work.phase !== "failed"} aria-label={`Use ${model.display}`} onClick={() => void flow.use(model, Boolean(model.verification?.passed))}>
                    {busy ? (flow.work?.phase === "switching" ? "Switching" : "Testing") : "Use"}
                  </Button>
                )
              )}
            </li>
          );
        })}
      </ul>
      {matching.length > SHOWN && <p className={styles.more}>{matching.length - SHOWN} more. Type a name to narrow the list.</p>}
      {matching.length === 0 && <p className={styles.more}>No model matches.</p>}
    </div>
  );
}

function Sends({ to, bill }: { to: ReactNode; bill: string }) {
  return (
    <p className={styles.sends}>
      Tracer sends evidence of new investigations to {to}, with names, addresses and secrets masked. {bill}
    </p>
  );
}

/** Claude Code or Codex: installed, signed in, allowed, then a model. */
export function AgentPanel({ agent, flow, locked, onChange }: { agent: Agent; flow: Flow; locked: boolean; onChange: () => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const service = serviceOf(agent.provider);
  const doing = async (work: () => Promise<unknown>) => {
    setBusy(true);
    setProblem("");
    try {
      await work();
      await onChange();
    } catch (error) {
      setProblem(problemText(error));
    } finally {
      setBusy(false);
    }
  };
  const again = (
    <Button size="sm" variant="ghost" busy={busy} icon={<RefreshCw size={14} aria-hidden="true" />} onClick={() => void doing(async () => undefined)}>
      Check again
    </Button>
  );
  return (
    <div className={styles.panel}>
      {problem && <Notice kind="error" title="That did not work">{problem}</Notice>}
      {!agent.installed && (
        <>
          <p>{agent.label} is not on this computer yet. Install it once, and Tracer finds it by itself.</p>
          <div className="actions">
            <a className="btn primary" href={agent.install_page} target="_blank" rel="noreferrer">
              Get {agent.label} <ExternalLink size={14} aria-hidden="true" />
            </a>
            {again}
          </div>
        </>
      )}
      {agent.installed && !agent.signed_in && (
        <>
          <p>{agent.label} is installed but not signed in. Run this in a terminal, then come back.</p>
          <Command text={agent.sign_in_command} />
          <div className="actions">{again}</div>
        </>
      )}
      {agent.installed && agent.signed_in && !agent.allowed && (
        <>
          <p>{agent.label} is ready on this computer and signed in. No key is needed.</p>
          <Sends to={service?.company ?? agent.label} bill={`It counts towards your ${agent.label} plan.`} />
          <div className="actions">
            <Button variant="primary" busy={busy} disabled={locked} onClick={() => void doing(() => modelsApi.allow(agent.provider, true))}>
              Connect {agent.label}
            </Button>
          </div>
        </>
      )}
      {agent.installed && agent.signed_in && agent.allowed && (
        <>
          <Choices models={agent.models} flow={flow} locked={locked} vendor={service?.vendor} />
          <Sends to={service?.company ?? agent.label} bill="It starts without tools, so it can only read what Tracer gives it." />
          {!locked && !agent.models.some((m) => m.active) && (
            <div className="actions">
              <Button size="sm" variant="ghost" busy={busy} onClick={() => void doing(() => modelsApi.allow(agent.provider, false))}>
                Disconnect
              </Button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

/** A service that is paid for with a key. */
export function ServicePanel({ service, flow, locked, onChange }: { service: Connection; flow: Flow; locked: boolean; onChange: () => Promise<void> }) {
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [models, setModels] = useState<OnlineModel[] | null>(null);
  const about = serviceOf(service.connection_id);
  const on = connected(service);
  const load = useCallback(() => {
    if (!on) return;
    setProblem("");
    void modelsApi
      .online(service.connection_id)
      .then((found) => setModels(found.models))
      .catch((error: unknown) => setProblem(problemText(error, "The list of models could not be loaded.")));
  }, [on, service]);
  useEffect(load, [load]);
  const doing = async (work: () => Promise<unknown>) => {
    setBusy(true);
    setProblem("");
    try {
      await work();
      await onChange();
    } catch (error) {
      setProblem(problemText(error, "The key could not be saved."));
    } finally {
      setBusy(false);
    }
  };
  const connect = (event: FormEvent) => {
    event.preventDefault();
    void doing(async () => {
      if (key.trim()) await modelsApi.saveKey(service.connection_id, key.trim());
      await modelsApi.allow(service.connection_id, true);
      setKey("");
    });
  };
  if (service.blocked) return <Notice kind="locked" title="Not available here">{service.blocked}</Notice>;
  return (
    <div className={styles.panel}>
      {problem && (
        <Notice kind="error" title="That did not work" action={on ? <Button size="sm" onClick={load}>Try again</Button> : undefined}>
          {problem}
        </Notice>
      )}
      {on ? (
        <>
          {models ? <Choices models={models} flow={flow} locked={locked} vendor={about?.vendor} /> : !problem && <Spinner label="Loading models" />}
          <p className={styles.sends}>
            Connected to <code>{service.hosts[0]}</code> with the key ending in <code>{service.key_hint}</code>.
          </p>
          {!locked && (
            <div className="actions">
              <Button
                size="sm"
                variant="ghost"
                busy={busy}
                onClick={() =>
                  void doing(async () => {
                    await modelsApi.allow(service.connection_id, false);
                    await modelsApi.forgetKey(service.connection_id);
                  })
                }
              >
                Disconnect and forget the key
              </Button>
            </div>
          )}
        </>
      ) : (
        <form onSubmit={connect}>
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
              disabled={locked}
            />
          </label>
          <p className={styles.sends}>
            The key is encrypted and never shown again.{" "}
            {service.key_url && (
              <a href={service.key_url} target="_blank" rel="noreferrer">
                Get a key <ExternalLink size={12} aria-hidden="true" />
              </a>
            )}
          </p>
          <Sends to={<code>{service.hosts[0]}</code>} bill={`${about?.company ?? "The service"} bills your account.`} />
          <div className="actions">
            <Button type="submit" variant="primary" busy={busy} disabled={locked || (!key.trim() && !service.key_hint)} icon={<KeyRound size={15} aria-hidden="true" />}>
              Connect
            </Button>
          </div>
        </form>
      )}
    </div>
  );
}

/** What a tile or a choice says about one company. */
export function providerState({ agents, connections }: Pick<SourceData, "agents" | "connections">, provider: Provider, using?: string) {
  const agent = agents.find((a) => a.provider === provider.agent);
  const service = connections.find((c) => c.connection_id === provider.key);
  const byPlan = Boolean(agent?.allowed && agent.signed_in);
  const byKey = Boolean(service && connected(service));
  const found = Boolean(agent?.installed && agent.signed_in);
  const inUse = using !== undefined && (using === provider.agent || using === provider.key);
  const said = inUse
    ? "In use"
    : byPlan
      ? "Connected with your plan"
      : byKey
        ? "Connected with a key"
        : found
          ? "Ready with your plan"
          : service?.blocked
            ? "Not available"
            : agent
              ? "Plan or API key"
              : "Needs a key";
  return { agent, service, byPlan, byKey, found, on: byPlan || byKey, said, offered: Boolean(agent || service) };
}

/** One company with both ways in: the plan the person already has, or a key that is paid per use. */
export function ProviderPanel({ provider, sources, using, ...panel }: { provider: Provider; sources: SourceData; using?: string; flow: Flow; locked: boolean; onChange: () => Promise<void> }) {
  const { agent, service, byPlan, byKey, found } = providerState(sources, provider);
  const first = using === provider.key || (using !== provider.agent && !byPlan && (byKey || !agent || (!found && Boolean(service) && !service?.blocked))) ? "key" : "plan";
  const [chosen, choose] = useState<"plan" | "key">(first);
  const way = agent && service ? chosen : agent ? "plan" : "key";
  return (
    <div className={styles.panel}>
      {agent && service && (
        <div className={styles.ways} role="group" aria-label={`How to use ${provider.label}`}>
          {(
            [
              ["plan", `Your ${provider.plan}`, `Through ${agent.label}. No key needed.`, byPlan],
              ["key", "API key", "Billed for each use. Good for teams.", byKey],
            ] as const
          ).map(([id, label, text, on]) => (
            <button key={id} type="button" aria-pressed={way === id} onClick={() => choose(id)}>
              <strong>
                {label}
                {on && <Check size={14} aria-label="Connected" />}
              </strong>
              <small>{text}</small>
            </button>
          ))}
        </div>
      )}
      {way === "plan" && agent && <AgentPanel agent={agent} {...panel} />}
      {way === "key" && service && <ServicePanel service={service} {...panel} />}
      {!agent && !service && <Notice kind="error" title="This is not available here" />}
    </div>
  );
}

function hostOf(address: string): string {
  try {
    return new URL(address.includes("://") ? address.trim() : `http://${address.trim()}`).hostname;
  } catch {
    return "";
  }
}

const EXAMPLES = [
  { name: "llama.cpp", text: "llama-server -hf Qwen/Qwen3-8B-GGUF --ctx-size 32768 --parallel 2" },
  { name: "vLLM", text: "vllm serve Qwen/Qwen3-8B --max-model-len 16384" },
];

export const answering = (server: ModelServer) => server.state !== "unreachable";

/** llama.cpp, vLLM, LM Studio and anything else that speaks the same protocol. */
export function ServersPanel({ found, flow, locked, onChange }: { found: ModelServers; flow: Flow; locked: boolean; onChange: () => Promise<void> }) {
  const [address, setAddress] = useState("");
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [refused, setRefused] = useState("");
  const shown = found.servers.filter((s) => !s.configured || answering(s));
  const doing = async (work: () => Promise<unknown>) => {
    setBusy(true);
    setProblem("");
    try {
      await work();
      await onChange();
    } catch (error) {
      setProblem(problemText(error, "The server could not be reached."));
    } finally {
      setBusy(false);
    }
  };
  const join = async (allow: string) => {
    if (allow) await modelsApi.allowDomain(allow, "Model server");
    setRefused("");
    try {
      await modelsApi.addServer(address.trim(), "", key.trim());
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) setRefused(hostOf(address));
      throw error;
    }
    setAddress("");
    setKey("");
  };
  const add = (event: FormEvent) => {
    event.preventDefault();
    void doing(() => join(""));
  };
  return (
    <div className={styles.panel}>
      {problem && (
        <Notice
          kind="error"
          title="That did not work"
          action={
            refused ? (
              <Button size="sm" busy={busy} onClick={() => void doing(() => join(refused))}>
                Allow {refused} and add
              </Button>
            ) : undefined
          }
        >
          {problem}
        </Notice>
      )}
      {shown.map((server) => (
        <section key={server.server_id} className={styles.server} aria-label={server.address}>
          <header>
            <ModelLogo family={kindOf(server).vendor} size={30} />
            <div>
              <h3>{kindOf(server).label}</h3>
              <code>{server.address.replace(/^https?:\/\//, "")}</code>
            </div>
            {!server.configured && !locked && (
              <button type="button" className="icon-btn" aria-label={`Remove ${server.address}`} disabled={busy} onClick={() => void doing(() => modelsApi.removeServer(server.server_id))}>
                <Trash2 size={15} aria-hidden="true" />
              </button>
            )}
          </header>
          {server.models.length > 0 ? <Choices models={server.models} flow={flow} locked={locked} /> : <p className={styles.sends}>{server.problem ?? "It serves no model yet."}</p>}
        </section>
      ))}
      {!shown.length && (
        <div>
          <p>Start a server on this computer and Tracer finds it. For example:</p>
          {EXAMPLES.map((example) => (
            <div key={example.name} className={styles.example}>
              <small>{example.name}</small>
              <Command text={example.text} />
            </div>
          ))}
        </div>
      )}
      <Button size="sm" variant="ghost" busy={busy} icon={<RefreshCw size={14} aria-hidden="true" />} onClick={() => void doing(async () => undefined)}>
        Look again
      </Button>
      {found.custom && !locked && (
        <form onSubmit={add}>
          <h3>Add a server by address</h3>
          <label className="field">
            Address
            <input value={address} onChange={(event) => setAddress(event.target.value)} placeholder="http://gpu-box:8000" autoComplete="off" spellCheck={false} required />
          </label>
          <label className="field">
            Key, if it needs one
            <input type="password" value={key} onChange={(event) => setKey(event.target.value)} autoComplete="off" />
          </label>
          <p className={styles.sends}>A server outside your own network joins the allowed domains, listed under Settings, Network.</p>
          <div className="actions">
            <Button type="submit" busy={busy} disabled={!address.trim()} icon={<Plus size={15} aria-hidden="true" />}>
              Add server
            </Button>
          </div>
        </form>
      )}
    </div>
  );
}
