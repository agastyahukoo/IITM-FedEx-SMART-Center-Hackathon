import { Notice } from "../components/Notice";
import { useFlow, type Target } from "../models/flow";
import { PROVIDERS } from "../models/services";
import { ProviderPanel, ServersPanel } from "../models/Sources";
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
  const provider = PROVIDERS.find((p) => p.id === kind);
  return (
    <StepFrame title={provider ? `Connect ${provider.label}` : "Connect a model server"} subtitle="Choose a model with Use. Tracer tests it first, with invented data." onBack={onBack}>
      {provider && <ProviderPanel provider={provider} sources={sources} flow={flow} locked={false} onChange={onChange} />}
      {!provider && sources.servers && <ServersPanel found={sources.servers} flow={flow} locked={false} onChange={onChange} />}
      {!provider && !sources.servers && <Notice kind="error" title="This is not available here" />}
    </StepFrame>
  );
}
