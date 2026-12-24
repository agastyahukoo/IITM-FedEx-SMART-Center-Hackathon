import { describe, expect, it } from "vitest";
import type { Catalogue, CatalogModel, Hardware } from "../models/types";
import { clampStep, diskShortfall, downloadTime, memoryFor, planChoices, preselect, unavailableReason } from "./plan";

function model(id: string, verdict: CatalogModel["fit"]["verdict"], extra: Partial<CatalogModel> = {}, diskOk = true): CatalogModel {
  return {
    id,
    name: `${id}:tag`,
    display: id,
    family: "Qwen",
    parameters_b: 8,
    quantisation: "Q4_K_M",
    size_gb: 5,
    context_length: 40960,
    licence: "Apache-2.0",
    licence_url: "",
    quality: 7,
    structured_output: "supported",
    notes: "",
    fit: { verdict, estimate_gb: 6, explanation: "", disk_ok: diskOk, disk_needed_gb: 5.3 },
    installed: false,
    active: false,
    ...extra,
  };
}

const hardware: Hardware = {
  cpu_model: "CPU",
  cpu_cores: 8,
  architecture: "x86_64",
  ram_total_gb: 32,
  ram_free_gb: 20,
  disk_total_gb: 500,
  disk_free_gb: 100,
  gpu_status: "nvidia",
  gpu_note: "",
  gpus: [{ name: "GPU", vram_total_mb: 12288, vram_free_mb: 11264 }],
  verdict: { tier: "mid-size", text: "" },
};

const catalogue = (models: CatalogModel[], best: string | null = models[0]?.id ?? null): Catalogue => ({
  models,
  recommendations: { best, faster: null, higher_quality: null },
});

describe("onboarding plan", () => {
  it("groups models into recommended, fitting and too large", () => {
    const groups = planChoices(catalogue([model("a", "gpu"), model("b", "cpu"), model("c", "wont_fit"), model("d", "gpu", {}, false)]), hardware, false);
    expect(groups.recommended.map((item) => [item.model.id, item.slot])).toEqual([["a", "Best for this machine"]]);
    expect(groups.fits.map((item) => item.model.id)).toEqual(["b"]);
    expect(groups.tooLarge.map((item) => item.model.id)).toEqual(["c", "d"]);
    expect(groups.tooLarge.every((item) => item.reason !== null)).toBe(true);
  });

  it("never recommends a model that is too large", () => {
    const groups = planChoices(catalogue([model("big", "wont_fit"), model("small", "cpu")], "big"), hardware, false);
    expect(groups.recommended).toEqual([]);
    expect(preselect(catalogue([model("big", "wont_fit"), model("small", "cpu")], "big"), hardware, false)).toBe("small:tag");
  });

  it("keeps an installed model available even offline or when the disk is short", () => {
    const installed = model("a", "gpu", { installed: true }, false);
    expect(unavailableReason(installed, hardware, true)).toBeNull();
    expect(planChoices(catalogue([installed]), hardware, true).recommended).toHaveLength(1);
    expect(unavailableReason(model("b", "gpu"), hardware, true)).toMatch(/offline/);
    expect(preselect(catalogue([model("b", "gpu"), installed], "b"), hardware, true)).toBe("a:tag");
  });

  it("states the reason with the numbers", () => {
    expect(unavailableReason(model("c", "wont_fit"), hardware, false)).toBe("Too large: needs about 6.0 GB of memory, and this machine has 20.0 GB free.");
    expect(unavailableReason(model("d", "gpu", {}, false), hardware, false)).toBe("Not enough disk space: needs about 5.3 GB, and 100 GB is free.");
  });

  it("compares a model with the memory it will use", () => {
    expect(memoryFor(model("a", "gpu"), hardware)).toEqual({ label: "video memory", needed: 6, available: 11 });
    expect(memoryFor(model("b", "cpu"), hardware)).toEqual({ label: "memory", needed: 6, available: 20 });
    expect(memoryFor(model("a", "cpu"), { ...hardware, gpus: [] }).label).toBe("memory");
  });

  it("reports when no model fits on the disk", () => {
    expect(diskShortfall(catalogue([model("a", "gpu", {}, false), model("b", "cpu", { fit: { verdict: "cpu", estimate_gb: 3, explanation: "", disk_ok: false, disk_needed_gb: 2.6 } })]), hardware)).toBe(2.6);
    expect(diskShortfall(catalogue([model("a", "gpu")]), hardware)).toBeNull();
  });

  it("estimates download time and clamps a saved step", () => {
    expect(downloadTime(5.2)).toBe("about 7 min at 100 Mbit/s");
    expect(downloadTime(0.1)).toBe("about 1 min at 100 Mbit/s");
    expect([clampStep(7), clampStep(0), clampStep(3)]).toEqual([4, 1, 3]);
  });
});
