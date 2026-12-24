import type { CatalogModel, Download, FitVerdict, InstalledModel } from "./types";

const UNITS = ["B", "KB", "MB", "GB", "TB"];

export function formatBytes(bytes: number): string {
  if (bytes <= 0) return "0 B";
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1000)), UNITS.length - 1);
  const value = bytes / 1000 ** index;
  return `${value >= 100 || index === 0 ? value.toFixed(0) : value.toFixed(1)} ${UNITS[index]}`;
}

export function formatGigabytes(gigabytes: number): string {
  return gigabytes >= 100 ? `${gigabytes.toFixed(0)} GB` : `${gigabytes.toFixed(1)} GB`;
}

export function formatSpeed(bytesPerSecond: number): string {
  return bytesPerSecond > 0 ? `${formatBytes(bytesPerSecond)}/s` : "starting";
}

export function formatEta(seconds: number | null): string {
  if (seconds === null) return "calculating";
  if (seconds < 5) return "a few seconds left";
  if (seconds < 60) return `${Math.round(seconds / 5) * 5} seconds left`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min left`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min left`;
}

export function shortDigest(digest: string): string {
  return digest.replace(/^sha256:/, "").slice(0, 12);
}

export function formatDate(iso: string | null): string {
  if (!iso) return "never";
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? "unknown"
    : date.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

export const FIT_LABEL: Record<FitVerdict, string> = {
  gpu: "Runs on GPU",
  cpu: "Runs on CPU, slower",
  wont_fit: "Won't fit",
};

const FAMILY_COLOURS: Record<string, string> = {
  qwen: "#5b4bd6",
  llama: "#0e7c86",
  gemma: "#c8461b",
  phi: "#0a7d4f",
  mistral: "#a8530b",
  deepseek: "#1e55b3",
};

const FALLBACK_COLOURS = ["#5b4bd6", "#0e7c86", "#c8461b", "#0a7d4f", "#a8530b", "#1e55b3", "#8a3b8f"];

export function familyOf(name: string, family?: string | null): string {
  if (family) return family;
  const bare = name.replace(/^hf\.co\//, "");
  const owner = bare.includes("/") ? bare.split("/")[1] ?? bare : bare;
  return owner.split(/[:\-_.]/)[0] ?? owner;
}

export function familyColour(family: string): string {
  const key = family.toLowerCase();
  const known = Object.entries(FAMILY_COLOURS).find(([prefix]) => key.startsWith(prefix));
  if (known) return known[1];
  const hash = [...key].reduce((sum, char) => sum + char.charCodeAt(0), 0);
  return FALLBACK_COLOURS[hash % FALLBACK_COLOURS.length] ?? "#5b4bd6";
}

export function monogramLetter(family: string): string {
  return (family.trim()[0] ?? "?").toUpperCase();
}

export type PrimaryAction = "download" | "test" | "activate" | "active" | "downloading" | "unavailable";

export function primaryAction(
  model: { installed: boolean; verified: boolean; active: boolean; downloading: boolean; fits: boolean },
  canDownload: boolean,
): PrimaryAction {
  if (model.active) return "active";
  if (model.downloading) return "downloading";
  if (model.installed) return model.verified ? "activate" : "test";
  if (!canDownload || !model.fits) return "unavailable";
  return "download";
}

export function isInstalledVerified(model: InstalledModel): boolean {
  return Boolean(model.verification?.passed);
}

export function matchesInstalled(model: CatalogModel, installed: InstalledModel[]): InstalledModel | undefined {
  return installed.find((item) => item.name === model.name);
}

export function isRunning(download: Download | null): boolean {
  return download !== null && (download.state === "queued" || download.state === "downloading" || download.state === "verifying");
}
