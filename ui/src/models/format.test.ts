import { describe, expect, it } from "vitest";
import {
  familyColour,
  familyOf,
  formatBytes,
  formatEta,
  formatSpeed,
  monogramLetter,
  primaryAction,
  shortDigest,
} from "./format";
import { checkRows, plainFailure } from "./verifyText";
import type { VerificationResult } from "./types";

const base = { installed: false, verified: false, active: false, downloading: false, fits: true };

describe("formatting", () => {
  it("formats sizes and speeds in decimal units", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(5_200_000_000)).toBe("5.2 GB");
    expect(formatBytes(520_000_000)).toBe("520 MB");
    expect(formatSpeed(42_000_000)).toBe("42.0 MB/s");
    expect(formatSpeed(0)).toBe("starting");
  });

  it("describes the time left in plain words", () => {
    expect(formatEta(null)).toBe("calculating");
    expect(formatEta(2)).toBe("a few seconds left");
    expect(formatEta(40)).toBe("40 seconds left");
    expect(formatEta(150)).toBe("3 min left");
    expect(formatEta(4000)).toBe("1 h 7 min left");
  });

  it("shortens digests", () => {
    expect(shortDigest("sha256:7177656e333a1234567890")).toBe("7177656e333a");
  });
});

describe("monograms", () => {
  it("derives a family and letter without any logo", () => {
    expect(familyOf("qwen3:8b")).toBe("qwen3");
    expect(familyOf("hf.co/bartowski/Llama-3.2-3B-GGUF:Q4_K_M")).toBe("Llama");
    expect(familyOf("anything", "Gemma")).toBe("Gemma");
    expect(monogramLetter("qwen")).toBe("Q");
    expect(monogramLetter("")).toBe("?");
  });

  it("gives known families a fixed colour and unknown ones a stable one", () => {
    expect(familyColour("Qwen")).toBe(familyColour("qwen3"));
    expect(familyColour("Qwen")).not.toBe(familyColour("Llama"));
    expect(familyColour("Obscure")).toBe(familyColour("Obscure"));
  });
});

describe("model card actions", () => {
  it("only offers Set active after a passed verification", () => {
    expect(primaryAction({ ...base, installed: true }, true)).toBe("test");
    expect(primaryAction({ ...base, installed: true, verified: true }, true)).toBe("activate");
    expect(primaryAction({ ...base, installed: true, verified: true, active: true }, true)).toBe("active");
  });

  it("blocks downloads when offline or when the model will not fit", () => {
    expect(primaryAction(base, true)).toBe("download");
    expect(primaryAction(base, false)).toBe("unavailable");
    expect(primaryAction({ ...base, fits: false }, true)).toBe("unavailable");
    expect(primaryAction({ ...base, installed: true }, false)).toBe("test");
  });

  it("shows progress while a download runs", () => {
    expect(primaryAction({ ...base, downloading: true }, true)).toBe("downloading");
  });
});

describe("verification text", () => {
  const failed: VerificationResult = {
    name: "m",
    digest: "sha256:abc",
    ollama_version: "0.9.6",
    passed: false,
    tokens_per_second: null,
    checks: [
      { check_id: "responds", label: "Responds to a prompt", passed: true, detail: "It answered." },
      { check_id: "structured", label: "Returns valid structured output", passed: false, detail: "bad" },
    ],
  };

  it("explains the first failure in plain words", () => {
    expect(plainFailure(failed)).toContain("strict format");
  });

  it("lists checks that never ran as skipped", () => {
    const rows = checkRows(failed);
    expect(rows.map((row) => row.check_id)).toEqual(["responds", "structured", "digest"]);
    expect(rows[2]?.detail).toContain("Not run");
  });
});
