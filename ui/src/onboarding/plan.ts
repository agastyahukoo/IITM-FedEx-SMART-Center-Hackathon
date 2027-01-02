import { formatGigabytes } from "../models/format";
import type { Catalogue, CatalogModel, Hardware } from "../models/types";

export const STAGES = ["Account", "AI", "Reviewer"] as const;
export type Stage = (typeof STAGES)[number];

/** Where setup stands, as the server keeps it: choose the kind of AI, set it up, download and test, first reviewer. */
export const STEP = { kind: 1, choose: 2, prepare: 3, reviewer: 4 } as const;
export const LINK_MBPS = 100;

const SLOTS = [
  { key: "best", label: "Best for this machine" },
  { key: "faster", label: "Faster" },
  { key: "higher_quality", label: "Higher quality" },
] as const;

export interface Option {
  model: CatalogModel;
  slot: string | null;
  reason: string | null;
}

export interface Choices {
  recommended: Option[];
  fits: Option[];
  tooLarge: Option[];
}

export interface Memory {
  label: string;
  needed: number;
  available: number;
}

export function clampStep(step: number): number {
  return Math.min(Math.max(Math.round(step) || 1, 1), STEP.reviewer);
}

export function videoMemoryGb(hardware: Hardware | null): number | null {
  const gpu = hardware?.gpus[0];
  return gpu ? gpu.vram_free_mb / 1024 : null;
}

export function memoryFor(model: CatalogModel, hardware: Hardware | null): Memory {
  const vram = videoMemoryGb(hardware);
  const ram = hardware?.ram_free_gb ?? 0;
  if (model.fit.verdict === "gpu" && vram !== null) return { label: "video memory", needed: model.fit.estimate_gb, available: vram };
  if (model.fit.verdict === "cpu" || vram === null) return { label: "memory", needed: model.fit.estimate_gb, available: ram };
  return vram >= ram
    ? { label: "video memory", needed: model.fit.estimate_gb, available: vram }
    : { label: "memory", needed: model.fit.estimate_gb, available: ram };
}

function tooLarge(model: CatalogModel): boolean {
  return !model.installed && (model.fit.verdict === "wont_fit" || !model.fit.disk_ok);
}

export function unavailableReason(model: CatalogModel, hardware: Hardware | null, offline: boolean): string | null {
  if (model.installed) return null;
  if (model.fit.verdict === "wont_fit") {
    const memory = memoryFor(model, hardware);
    return `Too large: needs about ${formatGigabytes(memory.needed)} of memory, and this machine has ${formatGigabytes(memory.available)} free.`;
  }
  if (!model.fit.disk_ok) {
    const free = hardware ? `, and ${formatGigabytes(hardware.disk_free_gb)} is free` : "";
    return `Not enough disk space: needs about ${formatGigabytes(model.fit.disk_needed_gb)}${free}.`;
  }
  if (offline) return "Downloads are off while offline, so this model cannot be fetched.";
  return null;
}

export function planChoices(catalogue: Catalogue | null, hardware: Hardware | null, offline: boolean): Choices {
  const models = catalogue?.models ?? [];
  const option = (model: CatalogModel, slot: string | null = null): Option => ({ model, slot, reason: unavailableReason(model, hardware, offline) });
  const recommended = SLOTS.flatMap(({ key, label }) => {
    const model = models.find((item) => item.id === catalogue?.recommendations[key]);
    return model && !tooLarge(model) ? [option(model, label)] : [];
  });
  const shown = new Set(recommended.map((item) => item.model.id));
  const rest = models.filter((model) => !shown.has(model.id));
  return {
    recommended,
    fits: rest.filter((model) => !tooLarge(model)).map((model) => option(model)),
    tooLarge: rest.filter(tooLarge).map((model) => option(model)),
  };
}

export function preselect(catalogue: Catalogue | null, hardware: Hardware | null, offline: boolean): string | null {
  const { recommended, fits } = planChoices(catalogue, hardware, offline);
  return [...recommended, ...fits].find((item) => item.reason === null)?.model.name ?? null;
}

export function downloadTime(sizeGb: number, mbps = LINK_MBPS): string {
  const minutes = Math.max(1, Math.round((sizeGb * 8000) / mbps / 60));
  return `about ${minutes} min at ${mbps} Mbit/s`;
}

export function diskShortfall(catalogue: Catalogue | null, hardware: Hardware | null): number | null {
  const models = (catalogue?.models ?? []).filter((model) => model.fit.verdict !== "wont_fit");
  if (!hardware || models.length === 0 || models.some((model) => model.installed || model.fit.disk_ok)) return null;
  return Math.min(...models.map((model) => model.fit.disk_needed_gb));
}
