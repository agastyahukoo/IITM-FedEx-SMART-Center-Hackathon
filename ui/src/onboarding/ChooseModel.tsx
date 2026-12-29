import { ChevronDown, ChevronUp } from "lucide-react";
import { useState } from "react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { FitBadge } from "../components/FitBadge";
import { Gauge } from "../components/Gauge";
import { ModelLogo } from "../components/ModelLogo";
import { Notice } from "../components/Notice";
import { Spinner } from "../components/Spinner";
import { formatGigabytes } from "../models/format";
import type { Catalogue, Hardware } from "../models/types";
import { downloadTime, memoryFor, planChoices, type Option } from "./plan";
import { StepFrame } from "./StepFrame";
import styles from "./Steps.module.css";

interface Props {
  catalogue: Catalogue | null;
  hardware: Hardware | null;
  loading: boolean;
  offline: boolean;
  selected: string | null;
  onSelect: (name: string) => void;
  onBack: () => void;
  onNext: () => void;
  onRules: () => void;
}

function Choice({ option, hardware, selected, onSelect }: { option: Option; hardware: Hardware | null; selected: boolean; onSelect: () => void }) {
  const { model, slot, reason } = option;
  const memory = memoryFor(model, hardware);
  const describedBy = `note-${model.id}`;
  return (
    <label className={`${styles.choice} ${selected ? styles.chosen : ""} ${reason ? styles.unavailable : ""}`}>
      <input type="radio" name="model" value={model.name} checked={selected} disabled={reason !== null} onChange={onSelect} aria-describedby={describedBy} />
      <ModelLogo family={model.family} vendor={model.vendor} size={38} />
      <span className={styles.choiceTitle}>
        <span className={styles.choiceName}>
          <strong>{model.display}</strong>
          {slot && <Badge tone={slot.startsWith("Best") ? "blue" : "neutral"}>{slot}</Badge>}
          {model.installed && <Badge tone="green">Installed</Badge>}
        </span>
        <small>{model.parameters_b}B · {model.quantisation} · {model.licence}</small>
      </span>
      <span className={styles.choiceSide}>
        <FitBadge verdict={model.fit.verdict} />
        <Gauge
          label={`Needs ${formatGigabytes(memory.needed)} of ${memory.label}`}
          value={memory.needed}
          max={Math.max(memory.needed, memory.available)}
          text={`${formatGigabytes(memory.available)} free`}
          short={memory.needed > memory.available}
        />
      </span>
      <span className={styles.choiceNote} id={describedBy}>
        {reason ?? (model.installed ? "Already on this machine, no download needed." : `${formatGigabytes(model.size_gb)} download, ${downloadTime(model.size_gb)}.`)}
        {model.eval_suitable === false && " A thinking model: not yet confirmed to give Tracer's strict format, so it is never suggested."}
      </span>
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

export function ChooseModel({ catalogue, hardware, loading, offline, selected, onSelect, onBack, onNext, onRules }: Props) {
  const [showLarge, setShowLarge] = useState(false);
  const { recommended, fits, tooLarge } = planChoices(catalogue, hardware, offline);
  const usable = [...recommended, ...fits].some((option) => option.reason === null);
  return (
    <StepFrame
      title="Choose a model"
      subtitle="Every model here is open and runs only on this machine. The suggested one is already selected; you can change it later under Models."
      onBack={onBack}
      next={{ label: "Continue", onClick: onNext, disabled: !selected }}
      aside={<Button variant="ghost" onClick={onRules}>Set up without a model</Button>}
    >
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
