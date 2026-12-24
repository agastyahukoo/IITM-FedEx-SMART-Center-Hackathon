import { familyOf, formatBytes, formatGigabytes } from "./format";
import type { BrowseItem, CatalogModel, Fit, InstalledModel } from "./types";

export interface CardModel {
  key: string;
  name: string;
  display: string;
  family: string;
  subtitle: string;
  size: string;
  licence: string | null;
  licenceUrl: string | null;
  fit: Fit | null;
  note: string;
  installed: boolean;
  verified: boolean;
  tested: boolean;
  active: boolean;
  speed: number | null;
  badge: string | null;
  unverifiedSource: boolean;
}

export function fromCatalogue(model: CatalogModel, installed: InstalledModel[], badge: string | null): CardModel {
  const local = installed.find((item) => item.name === model.name);
  return {
    key: model.id,
    name: model.name,
    display: model.display,
    family: model.family,
    subtitle: `${model.parameters_b}B parameters · ${model.quantisation}`,
    size: formatGigabytes(model.size_gb),
    licence: model.licence,
    licenceUrl: model.licence_url,
    fit: model.fit,
    note: model.notes,
    installed: model.installed || Boolean(local),
    verified: Boolean(local?.verification?.passed),
    tested: Boolean(local?.verification),
    active: model.active,
    speed: local?.verification?.tokens_per_second ?? null,
    badge,
    unverifiedSource: false,
  };
}

export function fromInstalled(model: InstalledModel, catalogue: CatalogModel[]): CardModel {
  const entry = catalogue.find((item) => item.name === model.name);
  const family = familyOf(model.name, model.family);
  return {
    key: model.name,
    name: model.name,
    display: model.display,
    family,
    subtitle: [model.parameter_size, model.quantisation].filter(Boolean).join(" · ") || model.name,
    size: formatBytes(model.size_bytes),
    licence: model.licence,
    licenceUrl: model.licence_url,
    fit: entry?.fit ?? null,
    note: entry?.fit.explanation ?? (model.catalogued ? "" : "Not in Tracer's curated list."),
    installed: true,
    verified: Boolean(model.verification?.passed),
    tested: Boolean(model.verification),
    active: model.active,
    speed: model.verification?.tokens_per_second ?? null,
    badge: null,
    unverifiedSource: !model.catalogued,
  };
}

export function fromBrowse(item: BrowseItem, installed: InstalledModel[]): CardModel {
  const name = item.name ?? item.repo ?? item.title;
  const local = installed.find((model) => model.name === name);
  return {
    key: name,
    name,
    display: item.tag ? `${item.title.replace(/^hf\.co\//, "")} · ${item.tag}` : item.title,
    family: familyOf(name),
    subtitle: item.source === "huggingface" ? "Hugging Face" : "Ollama library",
    size: item.size_gb ? formatGigabytes(item.size_gb) : "size unknown",
    licence: null,
    licenceUrl: null,
    fit: item.fit ?? null,
    note: item.fit?.explanation ?? "",
    installed: Boolean(local),
    verified: Boolean(local?.verification?.passed),
    tested: Boolean(local?.verification),
    active: Boolean(local?.active),
    speed: local?.verification?.tokens_per_second ?? null,
    badge: null,
    unverifiedSource: true,
  };
}
