import type { BrowseItem, BrowseSort } from "./types";
import type { CardModel } from "./view";

export const LIBRARIES = [
  { id: "all", label: "All" },
  { id: "picks", label: "Tracer's list" },
  { id: "ollama", label: "Ollama" },
  { id: "huggingface", label: "Hugging Face" },
] as const;
export const SIZES = [
  { id: "any", label: "Any size", from: 0, to: Infinity },
  { id: "small", label: "Up to 4B", from: 0, to: 4.5 },
  { id: "medium", label: "5B to 9B", from: 4.5, to: 9.5 },
  { id: "large", label: "10B to 20B", from: 9.5, to: 20.5 },
  { id: "huge", label: "Over 20B", from: 20.5, to: Infinity },
] as const;
export const SORTS = [
  { id: "downloads", label: "Most downloaded" },
  { id: "likes", label: "Most liked" },
  { id: "updated", label: "Newest" },
  { id: "smallest", label: "Smallest" },
] as const;

export interface Filters {
  library: (typeof LIBRARIES)[number]["id"];
  size: (typeof SIZES)[number]["id"];
  sort: (typeof SORTS)[number]["id"];
  fits: boolean;
}

export const USUAL_FILTERS: Filters = { library: "all", size: "any", sort: "downloads", fits: true };

/** The order to ask the libraries for. They cannot sort by size, so that happens here. */
export const askedSort = (sort: Filters["sort"]): BrowseSort => (sort === "smallest" ? "downloads" : sort);

function inSize(weights: number[], size: Filters["size"]): boolean {
  const range = SIZES.find((s) => s.id === size)!;
  return size === "any" || weights.some((w) => w > range.from && w <= range.to);
}

export function narrowPicks(cards: CardModel[], words: string, { library, size, sort, fits }: Filters): CardModel[] {
  if (library !== "all" && library !== "picks") return [];
  const wanted = words.trim().toLowerCase().split(/\s+/);
  const kept = cards.filter(
    (c) => wanted.every((w) => `${c.display} ${c.name} ${c.family}`.toLowerCase().includes(w)) && inSize(c.weight === null ? [] : [c.weight], size) && (!fits || c.installed || c.fit?.verdict !== "wont_fit"),
  );
  return sort === "smallest" ? kept.sort((a, b) => (a.sizeGb ?? 0) - (b.sizeGb ?? 0)) : kept;
}

export function narrowFound(items: BrowseItem[], { library, size, sort, fits }: Filters): BrowseItem[] {
  if (library === "picks") return [];
  const kept = items.filter((i) => (library === "all" || i.source === library) && (!fits || i.fits !== false) && inSize(i.parameters_b ?? [], size));
  const smallest = (i: BrowseItem) => Math.min(...(i.parameters_b ?? []), Infinity);
  if (sort === "smallest") return kept.sort((a, b) => smallest(a) - smallest(b));
  if (sort === "updated") return kept.sort((a, b) => (b.updated ?? "").localeCompare(a.updated ?? ""));
  return kept.sort((a, b) => (b[sort] ?? -1) - (a[sort] ?? -1));
}
