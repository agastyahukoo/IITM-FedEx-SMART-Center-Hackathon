import { ChevronDown, ChevronUp } from "lucide-react";
import { useState } from "react";
import { Button } from "../components/Button";
import { FitBadge } from "../components/FitBadge";
import { ModelLogo } from "../components/ModelLogo";
import { Notice } from "../components/Notice";
import { Spinner } from "../components/Spinner";
import { EngineActions, engineState } from "../models/Engine";
import { formatGigabytes } from "../models/format";
import type { Catalogue, Hardware, ServiceStatus } from "../models/types";
import { diskShortfall, downloadTime, memoryFor, planChoices, type Option } from "./plan";
import { StepFrame } from "./StepFrame";
import styles from "./Steps.module.css";

interface Props {
  catalogue: Catalogue | null;
  hardware: Hardware | null;
  status: ServiceStatus | null;
  loading: boolean;
  offline: boolean;
  selected: string | null;
  onSelect: (name: string) => void;
  onBack: () => void;
  onNext: () => void;
  onRetry: () => void;
}

function Choice({ option, hardware, selected, onSelect }: { option: Option; hardware: Hardware | null; selected: boolean; onSelect: () => void }) {
  const { model, slot, reason } = option;
  const memory = memoryFor(model, hardware);
  const describedBy = `note-${model.id}`;
  const note = reason ?? (model.installed ? "Already on this computer." : `${formatGigabytes(model.size_gb)} download, ${downloadTime(model.size_gb)}.`);
  return (
    <label className={`${styles.choice} ${selected ? styles.chosen : ""} ${reason ? styles.unavailable : ""}`}>
      <input type="radio" name="model" value={model.name} checked={selected} disabled={reason !== null} onChange={onSelect} aria-describedby={describedBy} />
      <ModelLogo family={model.family} vendor={model.vendor} size={40} />
      <span className={styles.choiceTitle}>
        <strong>
          {model.display}
          {slot && <em>{slot}</em>}
        </strong>
        <small id={describedBy}>
          {note}
          {model.eval_suitable === false && " A thinking model, not yet confirmed to keep Tracer's strict format."}
        </small>
      </span>
      {!reason && (
        <span className={styles.choiceSide}>
          <FitBadge verdict={model.fit.verdict} />
          <small>
            Needs {formatGigabytes(memory.needed)} of {formatGigabytes(memory.available)} {memory.label}
          </small>
        </span>
      )}
    </label>
  );
}

function Group({ title, options, hardware, selected, onSelect }: { title: string; options: Option[]; hardware: Hardware | null; selected: string | null; onSelect: (name: string) => void }) {
  return (
    <fieldset className={styles.choices}>
      <legend className={styles.groupTitle}>{title}</legend>
      {options.map((option) => (
        <Choice key={option.model.id} option={option} hardware={hardware} selected={selected === option.model.name} onSelect={() => onSelect(option.model.name)} />
      ))}
    </fieldset>
  );
}

export function ChooseModel({ catalogue, hardware, status, loading, offline, selected, onSelect, onBack, onNext, onRetry }: Props) {
  const [showLarge, setShowLarge] = useState(false);
  const { recommended, fits, tooLarge } = planChoices(catalogue, hardware, offline);
  const engine = status?.ollama_reachable !== false;
  const shortBy = diskShortfall(catalogue, hardware);
  const usable = [...recommended, ...fits].some((option) => option.reason === null);
  return (
    <StepFrame
      title="Choose a model"
      subtitle="These open models run only on this computer. You can change it later."
      onBack={onBack}
      next={{ label: "Continue", onClick: onNext, disabled: !selected || !engine }}
    >
      {!engine && status && (
        <Notice title={engineState(status) === "missing" ? "Ollama is missing" : engineState(status) === "starting" ? "The model runner is starting" : "Start the model runner first"} action={<EngineActions status={status} onChange={onRetry} primary />}>
          {engineState(status) === "missing" ? "It runs the models on this computer, and it is free." : "Tracer runs the models on this computer with Ollama."} This page continues by itself.
        </Notice>
      )}
      {shortBy !== null && (
        <Notice kind="warning" title="Not enough disk space" action={<Button size="sm" onClick={onRetry}>Check again</Button>}>
          The smallest model that fits needs about {formatGigabytes(shortBy)} free.
        </Notice>
      )}
      {!catalogue && loading && <Spinner label="Loading the model list…" />}
      {!catalogue && !loading && <Notice kind="error" title="The model list could not be loaded">Go back and check the model service, then try again.</Notice>}
      {catalogue && !usable && (
        <Notice kind="warning" title="No model can be used yet">
          {offline ? "Downloads are off and no listed model is installed." : "None of the listed models fits this machine's free memory and disk."}
        </Notice>
      )}
      {offline && usable && <Notice kind="offline" title="Offline mode">Only models already installed can be chosen.</Notice>}
      {recommended.length > 0 && <Group title="Recommended" options={recommended} hardware={hardware} selected={selected} onSelect={onSelect} />}
      {fits.length > 0 && <Group title="Also fits" options={fits} hardware={hardware} selected={selected} onSelect={onSelect} />}
      {tooLarge.length > 0 && (
        <>
          <button type="button" className="link" aria-expanded={showLarge} onClick={() => setShowLarge(!showLarge)}>
            {showLarge ? <ChevronUp size={16} aria-hidden="true" /> : <ChevronDown size={16} aria-hidden="true" />}
            {showLarge ? "Hide models that are too large" : tooLarge.length === 1 ? "Show 1 model that is too large" : `Show ${tooLarge.length} models that are too large`}
          </button>
          {showLarge && <Group title="Too large for this machine" options={tooLarge} hardware={hardware} selected={selected} onSelect={onSelect} />}
        </>
      )}
    </StepFrame>
  );
}
