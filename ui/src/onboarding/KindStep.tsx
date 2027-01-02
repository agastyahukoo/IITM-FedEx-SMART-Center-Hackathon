import { Gauge, MonitorDown, ScrollText } from "lucide-react";
import type { ReactNode } from "react";
import { ModelLogo } from "../components/ModelLogo";
import { Spinner } from "../components/Spinner";
import { kindOf, PROVIDERS, type Provider } from "../models/services";
import { answering, providerState } from "../models/Sources";
import type { Catalogue, Hardware } from "../models/types";
import type { SourceData } from "../models/useSources";
import { planChoices } from "./plan";
import { StepFrame } from "./StepFrame";
import styles from "./Steps.module.css";

export type Kind = "local" | Provider["id"] | "servers" | "rules";

interface Props {
  sources: SourceData;
  loaded: boolean;
  catalogue: Catalogue | null;
  hardware: Hardware | null;
  offline: boolean;
  onKind: (kind: Kind) => void;
}

interface Option {
  kind: Kind;
  logo: ReactNode;
  title: string;
  text: string;
  best?: boolean;
}

function stateOf(provider: Provider, { agent, service, found }: ReturnType<typeof providerState>): string {
  if (found) return `Your ${provider.plan} works here. ${agent?.label} is signed in.`;
  const key = service && !service.blocked;
  if (agent) return key ? `With your ${provider.plan} or an API key.` : `With your ${provider.plan}, through ${agent.label}.`;
  return `${provider.note}. Needs an API key.`;
}

export function KindStep({ sources, loaded, catalogue, hardware, offline, onKind }: Props) {
  const { recommended, fits } = planChoices(catalogue, hardware, offline);
  const best = [...recommended, ...fits].find((o) => o.reason === null)?.model;
  const running = sources.servers?.servers.find(answering);
  const online = PROVIDERS.map((p) => ({ p, state: providerState(sources, p) })).filter(({ state }) => state.agent || (state.service && !state.service.blocked && !offline));
  const options: Option[] = [
    { kind: "local", logo: <span className={styles.plain}><MonitorDown size={20} aria-hidden="true" /></span>, title: "On this computer", text: best ? `Free and private. ${best.display} runs well here.` : "Free and private, with an open model.", best: Boolean(best) },
    ...online.map(({ p, state }) => ({ kind: p.id, logo: <ModelLogo family={p.vendor} size={40} />, title: p.label, text: stateOf(p, state), best: !best && state.found })),
    ...(sources.servers
      ? [{ kind: "servers" as const, logo: <ModelLogo family={running ? kindOf(running).vendor : "server"} size={40} />, title: "A model server", text: running ? `${kindOf(running).label} is running on this computer.` : "llama.cpp, vLLM or LM Studio." }]
      : []),
    { kind: "rules", logo: <span className={styles.plain}><ScrollText size={20} aria-hidden="true" /></span>, title: "Rules only", text: "No AI. Investigations work fully without it." },
  ];
  return (
    <StepFrame title="Choose your AI" subtitle="Fixed rules find the cause either way. AI adds leads where the rules are stuck and replies to your questions.">
      {!loaded ? (
        <Spinner label="Looking at this computer" />
      ) : (
        <>
          <ul className={styles.kinds}>
            {options.map((o) => (
              <li key={o.kind}>
                <button type="button" onClick={() => onKind(o.kind)}>
                  {o.logo}
                  <span>
                    <strong>
                      {o.title}
                      {o.best && <em>Recommended</em>}
                    </strong>
                    <small>{o.text}</small>
                  </span>
                </button>
              </li>
            ))}
          </ul>
          {hardware && (
            <p className={styles.quiet}>
              <Gauge size={15} aria-hidden="true" /> {hardware.verdict.text}
            </p>
          )}
        </>
      )}
    </StepFrame>
  );
}
