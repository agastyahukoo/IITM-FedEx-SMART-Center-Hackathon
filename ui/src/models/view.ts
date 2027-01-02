import { familyOf, formatBytes, formatDate, formatGigabytes, shortDigest } from "./format";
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
  facts: [string, string][];
  sizeGb: number | null;
  /** Billions of parameters, when it is known. */
  weight: number | null;
  /** The memory it holds now, in bytes. Zero when it is only on the disk. */
  held: number;
}

const FORMAT = { supported: "Supported", partial: "Partly supported", unknown: "Not known" } as const;

function catalogueFacts(model: CatalogModel | undefined): [string, string][] {
  if (!model) return [];
  return [
    ["Parameters", `${model.parameters_b}B`],
    ["Quantisation", model.quantisation],
    ["Context", `${Math.round(model.context_length / 1024)}K tokens`],
    ["Structured answers", FORMAT[model.structured_output]],
  ];
}

function installedFacts(model: InstalledModel | undefined): [string, string][] {
  if (!model) return [];
  return [
    ["Version", shortDigest(model.digest)],
    ["Last test", model.verification ? `${model.verification.passed ? "Passed" : "Failed"}, ${formatDate(model.verification.verified_at)}` : "Not tested yet"],
  ];
}

export function fromCatalogue(model: CatalogModel, installed: InstalledModel[], badge: string | null): CardModel {
  const local = installed.find((item) => item.name === model.name);
  return {
    key: model.id,
    name: model.name,
    display: model.display,
    family: model.family,
    subtitle: `${model.parameters_b}B · ${model.quantisation}`,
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
    facts: [...catalogueFacts(model), ...installedFacts(local)],
    sizeGb: model.size_gb,
    weight: model.parameters_b,
    held: local?.loaded?.size_bytes ?? 0,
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
    note: entry?.notes ?? (model.catalogued ? "" : "Not in Tracer's curated list."),
    installed: true,
    verified: Boolean(model.verification?.passed),
    tested: Boolean(model.verification),
    active: model.active,
    speed: model.verification?.tokens_per_second ?? null,
    badge: null,
    unverifiedSource: !model.catalogued,
    facts: [
      ...(entry
        ? catalogueFacts(entry)
        : [model.parameter_size && ["Parameters", model.parameter_size], model.quantisation && ["Quantisation", model.quantisation]].filter((fact): fact is [string, string] => Boolean(fact))),
      ...installedFacts(model),
    ],
    sizeGb: model.size_bytes / 1e9,
    weight: entry?.parameters_b ?? null,
    held: model.loaded?.size_bytes ?? 0,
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
    facts: installedFacts(local),
    sizeGb: item.size_gb ?? null,
    weight: null,
    held: local?.loaded?.size_bytes ?? 0,
  };
}

const USUAL_TAG = /(?:^|:)(?:[\d.]+[bm]|Q4_K_M)$/i;
const RANK = { gpu: 0, cpu: 1, wont_fit: 3 } as const;
const rank = (card: CardModel) => (card.fit ? RANK[card.fit.verdict] : 2);

/** The versions of one model, with the one to take first: the largest usual one that the graphics card holds. */
export function orderVersions(cards: CardModel[]): { best: CardModel | null; ordered: CardModel[] } {
  const largest = (from: CardModel[]) => [...from].sort((a, b) => (b.sizeGb ?? 0) - (a.sizeGb ?? 0))[0] ?? null;
  const usable = cards.filter((c) => c.fit && c.fit.verdict !== "wont_fit" && c.fit.disk_ok);
  const onCard = usable.filter((c) => c.fit?.verdict === "gpu");
  const usual = onCard.filter((c) => USUAL_TAG.test(c.name));
  const best = largest(usual) ?? largest(onCard) ?? largest(usable.filter((c) => USUAL_TAG.test(c.name))) ?? usable[0] ?? null;
  const rest = cards.filter((c) => c !== best).sort((a, b) => rank(a) - rank(b));
  return { best, ordered: best ? [best, ...rest] : rest };
}
