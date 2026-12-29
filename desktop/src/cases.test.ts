import { cpSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { verify } from "../scripts/verify-cases.mjs";

const HELD = fileURLToPath(new URL("../cases", import.meta.url));
let root: string;

beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "tracer-cases-"));
  cpSync(HELD, root, { recursive: true });
});
afterEach(() => rmSync(root, { recursive: true, force: true }));

const at = (...parts: string[]) => join(root, ...parts);

function rewrite(id: string, name: string, change: (text: string) => string): void {
  const text = change(readFileSync(at(id, name), "utf8"));
  writeFileSync(at(id, name), text);
  const index = JSON.parse(readFileSync(at("index.json"), "utf8"));
  index.cases.find((c: { id: string }) => c.id === id).sha256[name] = createHash("sha256").update(text).digest("hex");
  writeFileSync(at("index.json"), JSON.stringify(index));
}

function edit(id: string, change: (pack: any) => void): void {
  rewrite(id, "package.json", (text) => {
    const pack = JSON.parse(text);
    change(pack);
    return JSON.stringify(pack);
  });
}

describe("the case library", () => {
  it("passes as it is kept", () => expect(verify(root)).toEqual([]));

  it("fails when a file changed after it was recorded", () => {
    writeFileSync(at("verified-rename", "usage.json"), "{}\n");
    expect(verify(root).join()).toContain("does not match its recorded hash");
  });

  it.each([
    ["AKIA" + "ABCDEFGHIJKLMNOP", "cloud key"],
    ["ghp_" + "a".repeat(36), "access token"],
    ["password=" + "hunter22", "password"],
    ["postgresql://reader:" + "letmein@db/app", "connection string"],
    ["someone" + "@company.test", "email address"],
    ["<script>alert(1)</script>", "markup"],
  ])("fails on %s", (planted, kind) => {
    rewrite("verified-rename", "report.md", (text) => `${text}\n${planted}\n`);
    expect(verify(root).join()).toContain(kind);
  });

  it("fails when a citation is missing from the package", () => {
    edit("verified-rename", (pack) => pack.evidence.records.splice(0, 1));
    expect(verify(root).join()).toContain("which the package does not hold");
  });

  it("fails when a causal link cites nothing", () => {
    edit("verified-rename", (pack) => (pack.diagnosis.causal_links[0].supporting_ids = []));
    expect(verify(root).join()).toContain("cites no evidence");
  });

  it("fails when withheld advice holds an edit", () => {
    edit("freight-conflict", (pack) => (pack.recommendation.before_after = "@@ -1 +1 @@"));
    const found = verify(root).join();
    expect(found).toContain("still holds an edit");
    expect(found).toContain("still shows a diff");
  });

  it("fails when the status and the decision disagree", () => {
    edit("verified-rename", (pack) => (pack.recommendation.decision.outcome = "withheld"));
    expect(verify(root).join()).toContain("its decision is withheld");
  });

  it("fails when a package already holds a decision", () => {
    edit("verified-rename", (pack) => (pack.review.decision_state = "approved"));
    expect(verify(root).join()).toContain("already holds a decision");
  });

  it("fails when a recording names another model", () => {
    edit("recorded-model", (pack) => (pack.run_declaration.model_name = "another"));
    expect(verify(root).join()).toContain("the model differs");
  });

  it("fails on a file that the index does not name", () => {
    writeFileSync(at("notes.txt"), "x");
    expect(verify(root).join()).toContain("notes.txt is not in the index");
  });
});
