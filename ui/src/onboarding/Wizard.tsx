import { useCallback, useEffect, useState } from "react";
import type { Session } from "../api";
import { Spinner } from "../components/Spinner";
import { modelsApi } from "../models/api";
import { useDownloads, useModelData, useVerification } from "../models/hooks";
import { useSources } from "../models/useSources";
import { ChooseModel } from "./ChooseModel";
import { KindStep, type Kind } from "./KindStep";
import { clampStep, preselect, STEP } from "./plan";
import { PrepareStep } from "./PrepareStep";
import { ReviewerStep } from "./ReviewerStep";
import { SetupWindow } from "./SetupWindow";
import { SignIn } from "./SignIn";
import { SourceStep } from "./SourceStep";

interface Props {
  session: Session | null;
  offline: boolean;
  notice?: string;
  onSession: (session: Session) => void;
  onFinished: (incidentId: string | null) => void;
}

export function Wizard({ session, offline, notice, onSession, onFinished }: Props) {
  const [step, setStep] = useState<number>(STEP.kind);
  const [kind, setKind] = useState<Kind>("local");
  const [modelName, setModelName] = useState<string | null>(null);
  const [restored, setRestored] = useState(false);
  const data = useModelData(session !== null);
  const sources = useSources(session !== null && data.status !== null);
  const reload = data.reload;
  const downloads = useDownloads(
    useCallback(() => void reload(), [reload]),
    modelName,
  );
  const verification = useVerification(reload);

  useEffect(() => {
    if (!session || restored) return;
    void modelsApi
      .setupState()
      .then((state) => {
        const saved = clampStep(state.step);
        setStep(saved < STEP.reviewer && !state.model_name ? STEP.kind : saved);
        setModelName(state.model_name);
      })
      .catch(() => undefined)
      .finally(() => setRestored(true));
  }, [session, restored]);

  const chosen = modelName ?? preselect(data.catalogue, data.hardware, offline);
  const go = (next: number, name: string | null) => {
    setStep(next);
    setModelName(name);
    if (next === STEP.choose) verification.reset();
    void modelsApi.saveSetupState(next, name).catch(() => undefined);
  };
  const choose = (next: Kind) => {
    setKind(next);
    if (next === "rules") go(STEP.reviewer, null);
    else if (next === "local") go(STEP.choose, chosen);
    else setStep(STEP.choose);
  };
  const entry = data.catalogue?.models.find((model) => model.name === modelName);
  const installed = data.installed.some((model) => model.name === modelName);

  if (!session) return <SignIn offline={offline} notice={notice} onSession={onSession} />;
  if (!restored)
    return (
      <div className="boot">
        <Spinner label="Loading setup" />
      </div>
    );
  return (
    <SetupWindow stage={step === STEP.reviewer ? "Reviewer" : "AI"}>
      {step === STEP.kind && (
        <KindStep sources={sources.data} loaded={sources.loaded || (data.problem !== null && !data.loading)} catalogue={data.catalogue} hardware={data.hardware} offline={offline} onKind={choose} />
      )}
      {step === STEP.choose && kind === "local" && (
        <ChooseModel
          catalogue={data.catalogue}
          hardware={data.hardware}
          status={data.status}
          loading={data.loading}
          offline={offline}
          selected={chosen}
          onSelect={setModelName}
          onRetry={() => void reload()}
          onBack={() => setStep(STEP.kind)}
          onNext={() => go(STEP.prepare, chosen)}
        />
      )}
      {step === STEP.choose && kind !== "local" && kind !== "rules" && (
        <SourceStep key={kind} kind={kind} sources={sources.data} onChange={sources.reload} onBack={() => setStep(STEP.kind)} onUsed={(target) => go(STEP.reviewer, target.name)} />
      )}
      {step === STEP.prepare && modelName && (
        <PrepareStep
          key={modelName}
          name={modelName}
          entry={entry}
          installed={installed}
          offline={offline}
          downloads={downloads}
          verification={verification}
          onBack={() => go(STEP.choose, modelName)}
          onChoose={() => go(STEP.choose, modelName)}
          onActivated={() => go(STEP.reviewer, modelName)}
        />
      )}
      {step === STEP.reviewer && <ReviewerStep modelName={modelName} onBack={() => setStep(STEP.kind)} onFinished={onFinished} />}
    </SetupWindow>
  );
}
