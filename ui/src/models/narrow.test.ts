import { expect, test } from "vitest";
import { narrowFound, narrowPicks, USUAL_FILTERS } from "./narrow";
import type { BrowseItem, Fit } from "./types";
import { fromBrowse, orderVersions, type CardModel } from "./view";

const item = (title: string, more: Partial<BrowseItem>): BrowseItem => ({ source: "ollama", title, name: title, verified: false, ...more });
const ITEMS = [
  item("big", { parameters_b: [70], fits: false, downloads: 900, updated: "2026-12-01" }),
  item("family", { parameters_b: [4, 8, 70], fits: true, downloads: 500, updated: "2026-10-01" }),
  item("tiny", { source: "huggingface", parameters_b: [0.6], fits: true, downloads: 20, likes: 7, updated: "2026-11-01" }),
  item("unknown", { parameters_b: [], fits: null, downloads: 1000 }),
];
const names = (found: { title: string }[]) => found.map((f) => f.title);

test("models that are too large are shown only when the person asks for all", () => {
  expect(names(narrowFound([...ITEMS], USUAL_FILTERS))).toEqual(["unknown", "family", "tiny"]);
  expect(names(narrowFound([...ITEMS], { ...USUAL_FILTERS, fits: false }))).toEqual(["unknown", "big", "family", "tiny"]);
});

test("library, size and order narrow the list together", () => {
  const all = { ...USUAL_FILTERS, fits: false };
  expect(names(narrowFound([...ITEMS], { ...all, library: "huggingface" }))).toEqual(["tiny"]);
  expect(names(narrowFound([...ITEMS], { ...all, size: "medium" }))).toEqual(["family"]);
  expect(names(narrowFound([...ITEMS], { ...all, sort: "updated" }))).toEqual(["big", "tiny", "family", "unknown"]);
  expect(names(narrowFound([...ITEMS], { ...all, sort: "likes" }))[0]).toBe("tiny");
  expect(names(narrowFound([...ITEMS], { ...all, sort: "smallest" }))[0]).toBe("tiny");
  expect(narrowFound([...ITEMS], { ...all, library: "picks" })).toEqual([]);
});

const fit = (verdict: Fit["verdict"]): Fit => ({ verdict, estimate_gb: 1, explanation: "", disk_ok: true, disk_needed_gb: 1 });
const version = (tag: string, size: number, verdict: Fit["verdict"]): CardModel => fromBrowse({ source: "ollama", title: "x", name: `x:${tag}`, tag, size_gb: size, verified: false, fit: fit(verdict) }, []);

test("the best version is the largest usual one on the graphics card, not the smallest file", () => {
  const made = orderVersions([version("Q2_K", 3, "gpu"), version("Q4_K_M", 5, "gpu"), version("Q8_0", 9, "gpu"), version("F16", 16, "wont_fit")]);
  expect(made.best?.name).toBe("x:Q4_K_M");
  expect(made.ordered.at(-1)?.name).toBe("x:F16");
  expect(orderVersions([version("4b", 2.5, "gpu"), version("8b", 5.2, "gpu"), version("32b", 20, "cpu")]).best?.name).toBe("x:8b");
  expect(orderVersions([version("70b", 43, "wont_fit")]).best).toBeNull();
});

test("the words have to match a model of Tracer's own list", () => {
  const card = { ...version("8b", 5, "gpu"), display: "Qwen3 8B", family: "Qwen", weight: 8.2 };
  expect(narrowPicks([card], "qwen 8", USUAL_FILTERS)).toHaveLength(1);
  expect(narrowPicks([card], "llama", USUAL_FILTERS)).toHaveLength(0);
  expect(narrowPicks([card], "", { ...USUAL_FILTERS, library: "ollama" })).toHaveLength(0);
});
