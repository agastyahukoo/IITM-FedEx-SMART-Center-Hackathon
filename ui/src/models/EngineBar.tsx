import { Download, Play, RefreshCw } from "lucide-react";
import { useState } from "react";
import { Button } from "../components/Button";
import { ModelLogo } from "../components/ModelLogo";
import { modelsApi, problemText } from "./api";
import { formatGigabytes } from "./format";
import type { EngineState, Hardware, ServiceStatus } from "./types";
import styles from "./EngineBar.module.css";

const SAID: Record<EngineState, { title: string; text: string }> = {
  running: { title: "Running", text: "Models on this computer are ready to use." },
  starting: { title: "Starting", text: "Ollama is starting. This takes a few seconds." },
  stopped: { title: "Not running", text: "Ollama runs the models on this computer. Tracer notices by itself when it is running." },
  missing: { title: "Not installed", text: "Ollama is a free program that runs models on this computer. Install it once and Tracer starts it by itself." },
};

export const engineState = (status: ServiceStatus | null): EngineState | null =>
  status && (status.ollama_state ?? (status.ollama_reachable ? "running" : "stopped"));

export function EngineActions({ status, onChange, primary = false }: { status: ServiceStatus; onChange: () => void; primary?: boolean }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const state = engineState(status);
  const start = async () => {
    setBusy(true);
    setProblem("");
    try {
      await modelsApi.startEngine();
      onChange();
    } catch (error) {
      setProblem(problemText(error, "Ollama could not be started."));
    } finally {
      setBusy(false);
    }
  };
  if (state === "running") return null;
  return (
    <div className="actions">
      {status.can_start_ollama && (
        <Button size="sm" variant={primary ? "primary" : "secondary"} busy={busy || state === "starting"} icon={<Play size={14} aria-hidden="true" />} onClick={() => void start()}>
          Start Ollama
        </Button>
      )}
      {state === "missing" && status.install_page && (
        <a className={`btn small ${primary ? "primary" : ""}`} href={status.install_page} target="_blank" rel="noreferrer">
          <Download size={14} aria-hidden="true" />
          Get Ollama
        </a>
      )}
      {!status.can_start_ollama && (
        <Button size="sm" variant="ghost" icon={<RefreshCw size={14} aria-hidden="true" />} onClick={onChange}>
          Check again
        </Button>
      )}
      {problem && <span role="alert" className="amber">{problem}</span>}
    </div>
  );
}

export function EngineBar({ status, hardware, onChange }: { status: ServiceStatus; hardware: Hardware | null; onChange: () => void }) {
  const state = engineState(status) ?? "stopped";
  const gpu = hardware?.gpus[0];
  const machine = hardware && [
    gpu ? `${gpu.name.replace(/^NVIDIA (GeForce )?/, "")}, ${formatGigabytes(gpu.vram_free_mb / 1024)} free` : "No graphics card found",
    `${formatGigabytes(hardware.ram_free_gb)} memory`,
    `${formatGigabytes(hardware.disk_free_gb)} disk`,
  ];
  return (
    <section className={styles.engine} aria-label="Model engine">
      <ModelLogo family="ollama" size={42} />
      <div>
        <h2>
          Ollama {status.ollama_version && <small>{status.ollama_version}</small>}
          <span className={styles[state]} role="status">
            {SAID[state].title}
          </span>
        </h2>
        <p>{state === "running" && machine ? machine.join(" · ") : SAID[state].text}</p>
      </div>
      <EngineActions status={status} onChange={onChange} primary />
    </section>
  );
}
