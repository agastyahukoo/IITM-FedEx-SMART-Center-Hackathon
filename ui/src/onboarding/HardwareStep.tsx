import { Cpu, MonitorCog } from "lucide-react";
import { Button } from "../components/Button";
import { Gauge } from "../components/Gauge";
import { Notice } from "../components/Notice";
import { Spinner } from "../components/Spinner";
import { formatGigabytes } from "../models/format";
import { EngineActions, engineState } from "../models/EngineBar";
import type { Catalogue, Hardware, ServiceStatus } from "../models/types";
import { diskShortfall } from "./plan";
import { StepFrame } from "./StepFrame";
import styles from "./Steps.module.css";

interface Props {
  hardware: Hardware | null;
  catalogue: Catalogue | null;
  loading: boolean;
  problem: string | null;
  status: ServiceStatus | null;
  offline: boolean;
  onRetry: () => void;
  onNext: () => void;
  onRules: () => void;
}

export function HardwareStep({ hardware, catalogue, loading, problem, status, offline, onRetry, onNext, onRules }: Props) {
  const engine = status?.ollama_reachable !== false;
  const gpu = hardware?.gpus[0];
  const shortBy = diskShortfall(catalogue, hardware);
  const failed = !hardware && !loading;
  return (
    <StepFrame
      title="Check this computer"
      subtitle="Tracer reads the graphics card, memory and disk to find models that will run well here."
      next={
        failed
          ? { label: "Try again", onClick: onRetry }
          : engine
            ? { label: "Continue", onClick: onNext, disabled: !hardware }
            : { label: "Set up without a model", onClick: onRules }
      }
      aside={
        engine || failed ? (
          <Button variant="ghost" onClick={onRules}>
            Set up without a model
          </Button>
        ) : undefined
      }
    >
      {!hardware && loading && <Spinner label="Checking this computer…" />}
      {failed && <Notice kind="error" title="The hardware check could not run">{problem ?? "The model service did not answer."}</Notice>}
      {hardware && !engine && (
        <Notice kind="info" title="An AI model is optional" below={status && <EngineActions status={status} onChange={onRetry} />}>
          Tracer finds causes with fixed rules, so it works without one.{" "}
          {engineState(status) === "missing"
            ? "To run a model on this computer, get Ollama first. This page continues by itself when it is running."
            : engineState(status) === "starting"
              ? "Ollama is starting. This page continues by itself."
              : "Ollama is installed but not running."}{" "}
          Online models can be added later under Models.
        </Notice>
      )}
      {hardware && (
        <>
          <p className={styles.verdict} role="status">{hardware.verdict.text}</p>
          <ul className={styles.specs} aria-label="This computer">
            <li>
              <MonitorCog size={20} aria-hidden="true" />
              <span><strong>Graphics</strong>{gpu ? gpu.name : "No graphics card found"}</span>
            </li>
            <li>
              <Cpu size={20} aria-hidden="true" />
              <span><strong>Processor</strong>{hardware.cpu_model || "Unknown processor"} · {hardware.cpu_cores} cores</span>
            </li>
          </ul>
          <div className={styles.meters}>
            {gpu && (
              <Gauge
                label="Video memory free"
                value={gpu.vram_free_mb / 1024}
                max={gpu.vram_total_mb / 1024}
                text={`${formatGigabytes(gpu.vram_free_mb / 1024)} of ${formatGigabytes(gpu.vram_total_mb / 1024)}`}
              />
            )}
            <Gauge label="Memory free" value={hardware.ram_free_gb} max={hardware.ram_total_gb} text={`${formatGigabytes(hardware.ram_free_gb)} of ${formatGigabytes(hardware.ram_total_gb)}`} />
            <Gauge
              label="Disk free"
              value={hardware.disk_free_gb}
              max={hardware.disk_total_gb}
              text={`${formatGigabytes(hardware.disk_free_gb)} of ${formatGigabytes(hardware.disk_total_gb)}`}
              short={shortBy !== null}
            />
          </div>
          {!gpu && (
            <Notice kind="info" title="No graphics card found">
              {hardware.gpu_note || "Models will run on the processor."} Answers will be slower, so smaller models are suggested.
            </Notice>
          )}
          {shortBy !== null && (
            <Notice kind="warning" title="Not enough disk space" action={<Button size="sm" onClick={onRetry}>Check again</Button>}>
              The smallest model that fits needs about {formatGigabytes(shortBy)} free. Free some space, then check again.
            </Notice>
          )}
          {problem && engine && <Notice kind="warning" title="The model engine needs attention">{problem}</Notice>}
          {offline && <Notice kind="offline" title="Offline mode">Only models already on this machine can be used.</Notice>}
        </>
      )}
    </StepFrame>
  );
}
