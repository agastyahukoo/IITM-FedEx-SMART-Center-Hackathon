import { Gauge, MonitorDown, ScrollText } from "lucide-react";
import type { ReactNode } from "react";
import { ModelLogo } from "../components/ModelLogo";
import { Spinner } from "../components/Spinner";
import { kindOf } from "../models/services";
import { answering } from "../models/Sources";
import type { Agent, Catalogue, Hardware } from "../models/types";
import type { SourceData } from "../models/useSources";
import { planChoices } from "./plan";
import { StepFrame } from "./StepFrame";
import styles from "./Steps.module.css";

export type Kind = "local" | "claude_code" | "codex" | "service" | "servers" | "rules";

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

const stateOf = (agent: Agent) => (!agent.installed ? "Not on this computer yet." : agent.signed_in ? "Found here and signed in. No key needed." : "Found here. Sign in to use it.");

export function KindStep({ sources, loaded, catalogue, hardware, offline, onKind }: Props) {
  const { recommended, fits } = planChoices(catalogue, hardware, offline);
  const best = [...recommended, ...fits].find((o) => o.reason === null)?.model;
  const running = sources.servers?.servers.find(answering);
  const keyed = sources.connections.some((c) => c.needs_key && !c.blocked);
  const options: Option[] = [
    { kind: "local", logo: <span className={styles.plain}><MonitorDown size={20} aria-hidden="true" /></span>, title: "On this computer", text: best ? `Free and private. ${best.display} runs well here.` : "Free and private, with an open model.", best: Boolean(best) },
    ...sources.agents.map((a) => ({ kind: a.provider as Kind, logo: <ModelLogo family={a.provider === "claude_code" ? "claudecode" : a.provider} size={40} />, title: a.label, text: stateOf(a), best: !best && a.installed && a.signed_in })),
    ...(keyed && !offline ? [{ kind: "service" as const, logo: <ModelLogo family="claude" size={40} />, title: "With an API key", text: "Claude, OpenAI or Ollama Cloud." }] : []),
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
