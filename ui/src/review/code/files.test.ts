import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import type { Pack } from "../../api";
import { applied, asYaml, filesOf, languageOf, patchOf } from "./files";

const pack = JSON.parse(readFileSync(new URL("../../../../desktop/cases/verified-rename/package.json", import.meta.url), "utf8")) as Pack;

describe("files of an investigation", () => {
  it("puts the failing revision first and adds the records that the change rests on", () => {
    const files = filesOf(pack);
    expect(files[0]).toMatchObject({ group: "code", name: "orders_stage.sql", language: "sql", failing: true, whole: true, firstLine: 1 });
    expect(files[0]?.text.split("\n")[15]).toBe("    src.net_cents as net_cents,");
    expect(files.filter((f) => f.group === "records").map((f) => f.name)).toContain("Schema snapshot");
  });

  it("applies the proposed change to the file that was read", () => {
    const text = filesOf(pack)[0]?.text ?? "";
    const next = applied(text, pack.recommendation.proposed_change?.diff ?? "");
    expect(next?.split("\n")[15]).toBe("    src.net_amount_minor as net_cents,");
    expect(next?.split("\n").length).toBe(text.split("\n").length);
    expect(applied("another file", pack.recommendation.proposed_change?.diff ?? "")).toBeNull();
  });

  it("writes a patch that turns the file into the draft", () => {
    const before = ["a", "b", "c", "d", "e", "f", "g"].join("\n");
    for (const after of ["a\nb\nc\nX\ne\nf\ng", "a\nb\nc\nd\ne\nf\ng\nh", "b\nc\nd\ne\nf\ng", "a\nb\nc\nd\nnew\nnewer\ne\nf\ng"]) {
      const patch = patchOf("models/x.sql", before, after);
      expect(applied(before, patch.trimEnd())).toBe(after);
    }
    expect(patchOf("models/x.sql", before, before)).toBe("");
  });

  it("shows a record as readable text", () => {
    expect(asYaml({ table: "raw", columns: [{ name: "id", type: "STRING" }], none: null, empty: [] })).toBe(
      "table: raw\ncolumns:\n  - { name: id, type: STRING }\nnone: null\nempty: []",
    );
    expect(languageOf("jobs/load.py")).toBe("python");
    expect(languageOf("README")).toBe("text");
  });
});
