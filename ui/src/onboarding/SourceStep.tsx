import { useState } from "react";
import { Notice } from "../components/Notice";
import { useFlow, type Target } from "../models/flow";
import { AgentPanel, ServersPanel, ServicePanel } from "../models/Sources";
import type { SourceData } from "../models/useSources";
import type { Kind } from "./KindStep";
import { StepFrame } from "./StepFrame";

interface Props {
  kind: Exclude<Kind, "local" | "rules">;
  sources: SourceData;
  onChange: () => Promise<void>;
  onBack: () => void;
  onUsed: (target: Target) => void;
}

/** Connects an assistant, a paid service or a model server. Choosing a model there finishes the step. */
export function SourceStep({ kind, sources, onChange, onBack, onUsed }: Props) {
  const flow = useFlow(onUsed, () => void onChange());
  const keyed = sources.connections.filter((c) => c.needs_key);
  const [chosen, choose] = useState<string | null>(null);
  const service = keyed.find((c) => c.connection_id === chosen) ?? keyed[0];
  const agent = sources.agents.find((a) => a.provider === kind);
  const title = agent ? `Connect ${agent.label}` : kind === "service" ? "Connect with an API key" : "Connect a model server";
  return (
    <StepFrame title={title} subtitle="Choose a model with Use. Tracer tests it first, with invented data." onBack={onBack}>
      {agent && <AgentPanel agent={agent} flow={flow} locked={false} onChange={onChange} />}
      {kind === "service" && service && (
        <>
          <div className="segment" role="group" aria-label="Service">
            {keyed.map((c) => (
              <button key={c.connection_id} type="button" aria-pressed={c === service} onClick={() => choose(c.connection_id)}>
                {c.label}
              </button>
            ))}
          </div>
          <ServicePanel key={service.connection_id} service={service} flow={flow} locked={false} onChange={onChange} />
        </>
      )}
      {kind === "servers" && sources.servers && <ServersPanel found={sources.servers} flow={flow} locked={false} onChange={onChange} />}
      {!agent && kind !== "service" && !(kind === "servers" && sources.servers) && <Notice kind="error" title="This is not available here" />}
    </StepFrame>
  );
}
