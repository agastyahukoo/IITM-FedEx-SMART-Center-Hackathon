import assert from "node:assert/strict";
import { after, afterEach, before, beforeEach, describe, it } from "node:test";
import { mkdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium, type Browser, type BrowserContext, type Page } from "playwright";
import { startFakeServer, type FakeServer } from "./fake-server.ts";

const here = dirname(fileURLToPath(import.meta.url));
const PORT = 4179;
const BASE = `http://127.0.0.1:${PORT}`;
const QWEN8 = "qwen3:8b-q4_K_M";
const QWEN4 = "qwen3:4b-q4_K_M";
const LLAMA = "llama3.1:8b-instruct-q4_K_M";
const shots = process.env["SHOTS"] ? join(here, "..", "..", "runs", "screens") : null;

const GOLDEN = JSON.parse(readFileSync(join(here, "golden-package.json"), "utf8")) as {
  identity: { incident_id: string };
  review: { subject: { text: string }; brief: { component: string; objection: { text: string }; decisive: { evidence_id: string } } };
  challenge: { scenarios: { role: string; explanation: string; proposal: "withheld" | "still_supported" | "cannot_assess" }[] };
};

let fake: FakeServer;
let browser: Browser;
let context: BrowserContext;
let page: Page;

async function reset(options: Record<string, unknown> = {}): Promise<void> {
  await fetch(`${BASE}/__reset`, { method: "POST", body: JSON.stringify(options) });
}

interface State {
  installed: string[];
  active: string | null;
  reviewers: string[];
  setup: { step: number; completed: boolean };
  writes: number;
  decided: { decision_state: string; question: string | null; reason: string | null } | null;
}

async function state(): Promise<State> {
  return (await fetch(`${BASE}/__state`)).json() as Promise<State>;
}

async function shot(name: string): Promise<void> {
  if (shots) {
    mkdirSync(shots, { recursive: true });
    await page.screenshot({ path: join(shots, `${name}-${page.viewportSize()?.width ?? 0}.png`), fullPage: true });
  }
}

async function lowContrast(): Promise<string[]> {
  return page.evaluate(() => {
    const rgb = (value: string): number[] => (value.match(/[\d.]+/g) ?? []).map(Number);
    const lum = ([r = 0, g = 0, b = 0]: number[]): number =>
      [r, g, b].map((c) => (c / 255 <= 0.03928 ? c / 255 / 12.92 : ((c / 255 + 0.055) / 1.055) ** 2.4)).reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i]!, 0);
    const background = (element: Element | null): number[] => {
      for (let node = element; node; node = node.parentElement) {
        const colour = rgb(getComputedStyle(node).backgroundColor);
        if (colour.length === 3 || (colour[3] ?? 0) > 0.9) return colour.slice(0, 3);
      }
      return [8, 8, 8];
    };
    const failures: string[] = [];
    for (const element of Array.from(document.querySelectorAll("body *"))) {
      const text = Array.from(element.childNodes).filter((node) => node.nodeType === 3).map((node) => node.textContent?.trim()).join("");
      const style = getComputedStyle(element);
      if (!text || style.visibility === "hidden" || element.closest("[aria-hidden=true], [disabled], [aria-disabled=true]") || element.getBoundingClientRect().width <= 1) continue;
      const [a, b] = [lum(rgb(style.color)), lum(background(element))];
      const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
      const large = parseFloat(style.fontSize) >= 24 || (parseFloat(style.fontSize) >= 18.66 && Number(style.fontWeight) >= 700);
      if (ratio < (large ? 3 : 4.5)) failures.push(`${text.slice(0, 40)} (${ratio.toFixed(2)})`);
    }
    return failures;
  });
}

async function checkContrast(): Promise<void> {
  assert.deepEqual(await lowContrast(), []);
}

async function signIn(user: string, password: string): Promise<void> {
  await page.getByLabel("Username").fill(user);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
}

const sideways = (): Promise<number> => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);

const dialogs = (): Promise<string[]> =>
  page.evaluate(() =>
    Array.from(document.querySelectorAll("[role=dialog]")).map((d) => `${d.querySelector("h2")?.textContent ?? ""}${d.closest("[aria-hidden=true]") ? " (hidden)" : ""}`),
  );

async function openGolden(user: string, password: string): Promise<void> {
  await page.goto(`${BASE}/#/incidents/${GOLDEN.identity.incident_id}`);
  await signIn(user, password);
  await page.getByRole("region", { name: "Summary of the incident" }).waitFor();
}

async function open(viewport = { width: 1366, height: 768 }): Promise<void> {
  context = await browser.newContext({ viewport, deviceScaleFactor: shots ? 2 : 1, reducedMotion: shots ? "reduce" : "no-preference" });
  page = await context.newPage();
  page.setDefaultTimeout(15000);
}

before(async () => {
  fake = await startFakeServer(PORT, join(here, "..", "dist"));
  browser = await chromium.launch(process.env["CHROMIUM_PATH"] ? { executablePath: process.env["CHROMIUM_PATH"] } : {});
});

after(async () => {
  try {
    await browser?.close();
  } finally {
    await fake?.close();
  }
});

beforeEach(async () => {
  await reset();
  await open();
});

afterEach(async () => {
  await context?.close();
});

describe("first-run onboarding", () => {
  it("walks an administrator through the four steps to the sample incident", async () => {
    await page.goto(BASE);
    await page.getByRole("heading", { name: "Welcome to Tracer" }).waitFor();
    await shot("0-sign-in");
    await checkContrast();
    await signIn("admin", "admin-pass");

    await page.getByRole("heading", { name: "Check this computer" }).waitFor();
    assert.equal(await page.locator('[aria-current="step"]').textContent(), "1Hardware");
    await page.getByText("Your PC can run mid-size models on its GPU.").waitFor();
    await page.getByRole("meter", { name: "Video memory free" }).waitFor();
    await page.getByRole("meter", { name: "Disk free" }).waitFor();
    await shot("1-hardware");
    await checkContrast();
    await page.getByRole("button", { name: "Continue" }).click();

    await page.getByRole("heading", { name: "Choose a model" }).waitFor();
    assert.equal(await page.getByRole("radio", { name: /Qwen3 8B/ }).isChecked(), true);
    await page.getByRole("group", { name: "Recommended" }).waitFor();
    await page.getByRole("group", { name: "Also fits" }).getByText("DeepSeek-R1 8B").waitFor();
    await page.getByText(/thinking model/).waitFor();
    await page.getByRole("img", { name: "Qwen logo" }).first().waitFor();
    await page.getByRole("group", { name: "Recommended" }).getByText(/5.2 GB download, about 7 min at 100 Mbit\/s/).waitFor();
    await shot("2-choose");
    await page.getByRole("button", { name: "Show 1 model that is too large" }).click();
    const large = page.getByRole("group", { name: "Too large for this machine" });
    assert.equal(await large.getByRole("radio", { name: /Mistral Nemo 12B/ }).isDisabled(), true);
    await large.getByText(/Too large: needs about 24.5 GB of memory, and this machine has 21.4 GB free/).waitFor();
    await shot("2b-choose-too-large");
    await checkContrast();
    await page.getByRole("button", { name: "Continue" }).click();

    await page.getByRole("heading", { name: "Downloading Qwen3 8B" }).waitFor();
    await page.getByRole("progressbar", { name: "Downloading Qwen3 8B" }).waitFor();
    await shot("3-download");
    await page.getByRole("heading", { name: "Testing Qwen3 8B" }).waitFor();
    await shot("3b-test");
    await page.getByRole("heading", { name: "Qwen3 8B is ready" }).waitFor();
    assert.equal(await page.getByRole("button", { name: "Continue" }).count(), 0);
    await shot("3c-ready");
    await checkContrast();
    await page.getByRole("button", { name: "Use this model" }).click();

    await page.getByRole("heading", { name: "Create the first reviewer" }).waitFor();
    await page.getByLabel("Reviewer username").fill("maya");
    await page.getByLabel("Password", { exact: true }).fill("a long enough password");
    await page.getByLabel("Repeat the password").fill("a long enough password");
    await shot("4-reviewer");
    await checkContrast();
    await page.getByRole("button", { name: "Create reviewer" }).click();
    await page.getByRole("heading", { name: "Setup is complete" }).waitFor();
    await shot("4b-complete");
    await checkContrast();
    await page.getByRole("button", { name: "Run the sample incident" }).click();
    await page.getByText("Investigating").waitFor();

    const after = await state();
    assert.equal(after.active, QWEN8);
    assert.deepEqual(after.reviewers, ["maya"]);
    assert.equal(after.setup.completed, true);
    await page.getByRole("button", { name: /Active model qwen3:8b-q4_K_M/ }).waitFor();
  });

  it("resumes the same step and download after a refresh", async () => {
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("heading", { name: "Choose a model" }).waitFor();
    await page.getByRole("radio", { name: /Qwen3 4B/ }).check();
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("heading", { name: "Downloading Qwen3 4B" }).waitFor();
    await page.reload();
    await page.getByRole("heading", { name: /Qwen3 4B/ }).waitFor();
    await page.getByRole("heading", { name: "Qwen3 4B is ready" }).waitFor();
    assert.equal((await state()).setup.step, 3);
    assert.ok((await state()).installed.includes(QWEN4));
    assert.equal((await state()).installed.length, 1);
  });

  it("skips the download for a model that is already installed", async () => {
    await reset({ installed: [QWEN8] });
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("radio", { name: /Qwen3 8B/ }).waitFor();
    await page.getByText("Already on this machine, no download needed.").waitFor();
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByText("Already on this machine, so nothing was downloaded.").waitFor();
    await page.getByRole("heading", { name: "Qwen3 8B is ready" }).waitFor();
    await shot("3d-model-present");
  });

  it("names the failed check and offers a way forward", async () => {
    await reset({ failVerification: true, installed: [QWEN8] });
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("heading", { name: "Qwen3 8B did not pass the test" }).waitFor();
    await page.getByText("Failed check: Returns valid structured output").waitFor();
    await page.getByRole("alert").filter({ hasText: "strict format" }).waitFor();
    assert.equal(await page.getByRole("button", { name: "Use this model" }).count(), 0);
    await shot("3e-test-failed");
    await checkContrast();
    await page.getByRole("button", { name: "Choose a different model" }).click();
    await page.getByRole("heading", { name: "Choose a model" }).waitFor();
  });

  it("explains a failed download and retries it", async () => {
    await reset({ failDownload: true });
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("heading", { name: "The download did not finish" }).waitFor();
    await page.getByText("The connection to the model library was lost at 30%.").waitFor();
    await shot("3f-download-failed");
    await checkContrast();
    await page.getByRole("button", { name: "Try the download again" }).click();
    await page.getByRole("heading", { name: "Qwen3 8B is ready" }).waitFor();
  });

  it("suggests small models when there is no graphics card", async () => {
    await reset({ noGpu: true });
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByText("Your PC can run small models on its processor.").waitFor();
    await page.getByText("No graphics card found").first().waitFor();
    assert.equal(await page.getByRole("meter", { name: "Video memory free" }).count(), 0);
    await shot("1b-no-gpu");
    await checkContrast();
    await page.getByRole("button", { name: "Continue" }).click();
    assert.equal(await page.getByRole("radio", { name: /Qwen3 4B/ }).isChecked(), true);
  });

  it("warns when the disk is too small", async () => {
    await reset({ smallDisk: true });
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByText("Your PC can run mid-size models on its GPU.").waitFor();
    assert.equal(await page.getByText("Not enough disk space").count(), 0);
    await page.getByRole("button", { name: "Continue" }).click();
    assert.equal(await page.getByRole("radio", { name: /Qwen3 4B/ }).isChecked(), true);
    await page.getByRole("button", { name: /too large/ }).click();
    await page.getByText(/Not enough disk space: needs about 5.5 GB, and 3.0 GB is free/).first().waitFor();
    await shot("2c-disk-short");
    await checkContrast();
  });

  it("shows a loading state while the hardware check runs", async () => {
    await reset({ hardwareDelayMs: 1500 });
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByText("Checking this computer…").waitFor();
    assert.equal(await page.getByRole("button", { name: "Continue" }).isDisabled(), true);
    await shot("1c-loading");
    await page.getByText("Your PC can run mid-size models on its GPU.").waitFor();
  });

  it("works from the keyboard and fits a narrow screen at every step", async () => {
    await context.close();
    await open({ width: 390, height: 844 });
    await reset({ installed: [QWEN8] });
    await page.goto(BASE);
    await page.getByLabel("Username").focus();
    await page.keyboard.type("admin");
    await page.keyboard.press("Tab");
    await page.keyboard.type("admin-pass");
    await page.keyboard.press("Enter");
    await page.getByText("Step 1 of 4 · Hardware").waitFor();
    await page.getByText("Your PC can run mid-size models on its GPU.").waitFor();
    assert.equal(await page.evaluate(() => document.activeElement?.textContent), "Check this computer");
    assert.ok((await sideways()) <= 0, "hardware step scrolls sideways");
    await shot("narrow-1-hardware");
    await page.getByRole("button", { name: "Continue" }).focus();
    await page.keyboard.press("Enter");
    await page.getByText("Step 2 of 4 · Choose a model").waitFor();
    assert.ok((await sideways()) <= 0, "choose step scrolls sideways");
    await shot("narrow-2-choose");
    await page.getByRole("radio", { name: /Qwen3 8B/ }).focus();
    await page.keyboard.press("ArrowDown");
    assert.equal(await page.getByRole("radio", { name: /Qwen3 8B/ }).isChecked(), false);
    await page.keyboard.press("ArrowUp");
    assert.equal(await page.getByRole("radio", { name: /Qwen3 8B/ }).isChecked(), true);
    await page.getByRole("button", { name: "Continue" }).focus();
    await page.keyboard.press("Enter");
    await page.getByRole("heading", { name: "Qwen3 8B is ready" }).waitFor();
    assert.ok((await sideways()) <= 0, "prepare step scrolls sideways");
    await shot("narrow-3-ready");
    await page.getByRole("button", { name: "Use this model" }).click();
    await page.getByRole("heading", { name: "Create the first reviewer" }).waitFor();
    assert.ok((await sideways()) <= 0, "reviewer step scrolls sideways");
    await shot("narrow-4-reviewer");
  });

  it("disables downloads and says why when offline", async () => {
    await reset({ offline: true });
    await page.goto(BASE);
    await page.getByText("Offline mode").waitFor();
    await signIn("admin", "admin-pass");
    await page.getByText("Your PC can run mid-size models on its GPU.").waitFor();
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByText("No model can be used yet").waitFor();
    assert.equal(await page.getByRole("radio", { name: /Qwen3 8B/ }).isDisabled(), true);
    await page.getByText("Downloads are off while offline, so this model cannot be fetched.").first().waitFor();
    assert.equal(await page.getByRole("button", { name: "Continue" }).isDisabled(), true);
    await shot("2d-offline");
    await checkContrast();
  });
});

describe("model manager", () => {
  const seeded = { completed: true, installed: [QWEN8, QWEN4], active: QWEN8 };

  it("lets an administrator test and switch the active model, then delete the old one", async () => {
    await reset(seeded);
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByRole("button", { name: /Active model qwen3:8b/ }).click();
    await page.getByRole("menuitem", { name: "Manage models" }).click();
    await page.getByRole("heading", { name: "Models", exact: true }).waitFor();
    await page.getByRole("region", { name: "Active model" }).getByText(QWEN8).waitFor();
    await shot("manager-installed");

    const card = page.getByRole("article", { name: "Qwen3 4B" });
    await card.getByRole("button", { name: "Test model" }).click();
    await page.getByRole("dialog").getByText("Passed").first().waitFor();
    await shot("manager-verify");
    await page.getByRole("dialog").getByRole("button", { name: "Set active" }).click();
    await page.getByText(`${QWEN4} is now the active model`).waitFor();
    assert.equal((await state()).active, QWEN4);
    await shot("manager-switched");

    await page.getByRole("article", { name: "Qwen3 8B" }).getByRole("button", { name: "Delete Qwen3 8B" }).click();
    await page.getByRole("alertdialog").getByText("Delete Qwen3 8B?").waitFor();
    await shot("manager-delete");
    await page.getByRole("button", { name: "Delete model" }).click();
    await page.getByText("Qwen3 8B was deleted.").waitFor();
    assert.deepEqual((await state()).installed, [QWEN4]);
  });

  it("switches between tested models from the header menu", async () => {
    await reset({ ...seeded, installed: [QWEN8, QWEN4, LLAMA], verified: [QWEN4] });
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByRole("button", { name: /Active model qwen3:8b/ }).click();
    const menu = page.getByRole("menu");
    const current = menu.getByRole("menuitemradio", { name: new RegExp(QWEN8) });
    await current.waitFor();
    assert.equal(await current.getAttribute("aria-checked"), "true");
    const untested = menu.getByRole("menuitemradio", { name: new RegExp(LLAMA) });
    assert.equal(await untested.getAttribute("aria-disabled"), "true");
    await untested.getByText("Not tested yet").waitFor();
    await checkContrast();
    await shot("model-menu");
    await page.keyboard.press("ArrowDown");
    await page.waitForFunction((name) => document.activeElement?.textContent?.startsWith(name), QWEN8);
    await page.keyboard.press("ArrowDown");
    await page.waitForFunction((name) => document.activeElement?.textContent?.startsWith(name), QWEN4);
    await page.keyboard.press("Enter");
    await menu.locator(`[role=menuitemradio][aria-checked=true]`, { hasText: QWEN4 }).waitFor();
    assert.equal((await state()).active, QWEN4);
    await page.keyboard.press("Escape");
    assert.equal(await menu.count(), 0);
    await page.getByRole("button", { name: `Active model ${QWEN4}. Choose model` }).waitFor();
  });

  it("downloads a recommended model and shows its progress", async () => {
    await reset(seeded);
    await page.goto(`${BASE}/#/models`);
    await signIn("admin", "admin-pass");
    await page.getByRole("tab", { name: "Recommended" }).click();
    await page.getByText("Best for this machine").first().waitFor();
    await shot("manager-recommended");
    await page.getByRole("article", { name: "Llama 3.1 8B" }).getByRole("button", { name: "Download" }).click();
    await page.getByRole("progressbar", { name: "Downloading Llama 3.1 8B" }).waitFor();
    await page.getByText("Download finished. Test the model before using it.").waitFor();
    assert.ok((await state()).installed.some((name) => name.startsWith("llama3.1")));
  });

  it("keeps the browse tab behind an Advanced switch with a clear warning", async () => {
    await reset(seeded);
    await page.goto(`${BASE}/#/models`);
    await signIn("admin", "admin-pass");
    await page.getByRole("tab", { name: "Browse" }).click();
    assert.equal(await page.getByText("Not verified by Tracer").count(), 0);
    await page.getByRole("switch").click();
    await page.getByText("Not verified by Tracer").first().waitFor();
    await page.getByLabel("Search models").fill("phi");
    await page.getByRole("button", { name: "Search" }).click();
    await page.getByRole("list", { name: "Search results" }).waitFor();
    await shot("manager-browse");
  });

  it("explains that downloads are off when the system is offline", async () => {
    await reset({ ...seeded, offline: true });
    await page.goto(`${BASE}/#/models`);
    await signIn("admin", "admin-pass");
    await page.getByText("Offline mode").first().waitFor();
    await page.getByRole("tab", { name: "Recommended" }).click();
    const button = page.getByRole("article", { name: "Llama 3.1 8B" }).getByRole("button", { name: "Downloads off" });
    assert.equal(await button.isDisabled(), true);
    await page.getByRole("tab", { name: "Browse" }).click();
    await page.getByRole("switch").click();
    await page.getByText("Browsing is off").waitFor();
    await shot("manager-offline");
  });

  it("shows reviewers the active model without any controls", async () => {
    await reset(seeded);
    await page.goto(BASE);
    await signIn("rita", "rita-pass");
    await page.getByRole("button", { name: /Active model qwen3:8b/ }).click();
    const menu = page.getByRole("menu");
    await menu.getByText("Only an administrator can change the model.").waitFor();
    await checkContrast();
    await shot("model-menu-reviewer");
    assert.equal(await menu.getByRole("menuitemradio").count(), 0);
    assert.equal(await menu.getByRole("menuitem", { name: "Manage models" }).count(), 0);
    await page.keyboard.press("Escape");
    assert.equal(await page.getByRole("link", { name: "Models" }).count(), 0);
    await page.goto(`${BASE}/#/models`);
    await page.getByText("Only an administrator can change it.").waitFor();
    assert.equal(await page.getByRole("button", { name: /Download|Set active|Delete/ }).count(), 0);
    await shot("reviewer-readonly");
  });
});

describe("incident review", () => {
  const seeded = { completed: true, installed: [QWEN8, QWEN4], active: QWEN8 };

  it("opens claims, calculations and sources from the summary", async () => {
    await reset(seeded);
    const golden = JSON.parse(readFileSync(join(here, "golden-package.json"), "utf8")) as {
      identity: { incident_id: string };
      diagnosis: { narrative: { cites: string[] }[]; claims: { claim_id: string; statement: string; supporting_ids: string[] }[] };
    };
    const first = golden.diagnosis.narrative[0]?.cites[0] ?? "";
    const claim = golden.diagnosis.claims.find((c) => c.claim_id === first);
    assert.ok(claim);
    await page.goto(`${BASE}/#/incidents/${golden.identity.incident_id}`);
    await signIn("rita", "rita-pass");
    await page.getByRole("heading", { name: "Summary" }).waitFor();
    await page.getByRole("button", { name: "Evidence " + first }).first().click();
    const drawer = page.getByRole("dialog");
    await drawer.getByRole("heading", { name: "Claim " + first }).waitFor();
    await drawer.getByText(claim.statement).waitFor();
    assert.equal(await drawer.getByText("Not in this package").count(), 0);
    const calculation = claim.supporting_ids.find((i) => i.startsWith("D"));
    const source = claim.supporting_ids.find((i) => i.startsWith("E"));
    assert.ok(calculation && source);
    await drawer.getByRole("button", { name: "Evidence " + calculation }).click();
    await drawer.getByRole("heading", { name: "Calculation " + calculation }).waitFor();
    await checkContrast();
    await shot("claim-drawer");
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "Evidence " + first }).first().click();
    await page.getByRole("dialog").getByRole("button", { name: "Evidence " + source }).click();
    await page.getByRole("dialog").getByRole("heading", { name: "Evidence " + source }).waitFor();
    await page.getByRole("dialog").getByText("Sanitized record").waitFor();
  });

  it("shows who a proposal touches, what comes first and when to stop", async () => {
    await reset(seeded);
    const golden = JSON.parse(readFileSync(join(here, "golden-package.json"), "utf8")) as {
      identity: { incident_id: string };
      evidence: { records: { evidence_id: string; source_type: string }[] };
      recommendation: {
        prerequisites: string[];
        stop_conditions: string[];
        affected_components: { name: string }[];
        rehearsal: { summary: string; assumptions: string[] };
      };
      prevention: { summary: string };
    };
    const advice = golden.recommendation;
    assert.ok(advice.stop_conditions.length > 1 && advice.affected_components.length > 1);
    await page.goto(`${BASE}/#/incidents/${golden.identity.incident_id}`);
    await signIn("rita", "rita-pass");
    const cited = page.locator("section.overview .why .refs button");
    await cited.first().waitFor();
    const chips = await cited.allInnerTexts();
    const shown = new Map(golden.evidence.records.map((r) => [r.evidence_id, r.source_type]));
    assert.ok(chips.length > 3 && chips.every((c) => !["alert", "freshness_sample"].includes(shown.get(c) ?? "") && !c.startsWith("D")), chips.join());
    assert.ok(chips.some((c) => shown.get(c) === "schema_snapshot"), chips.join());
    await page.getByRole("button", { name: "See the change and its checks" }).click();
    for (const title of ["Look at before acting", "Look at after acting", "Hurt by the incident", "Would receive the change", "Risks", "Validation plan · not executed", "Stop conditions", "Rollback", "Catch it next time"])
      await page.getByRole("heading", { name: title }).waitFor();
    for (const line of [...advice.stop_conditions, ...advice.prerequisites]) await page.getByText(line).first().waitFor();
    for (const one of advice.affected_components) await page.getByText(one.name).first().waitFor();
    const tried = page.getByRole("region", { name: "Rehearsal of the change" });
    await tried.getByText(advice.rehearsal.summary).waitFor();
    assert.equal(await tried.locator("ol > li").count(), 3);
    assert.equal(await tried.locator("li.stopped").count(), 1);
    await tried.getByText("What this does and does not show").click();
    for (const line of advice.rehearsal.assumptions) await tried.getByText(line).waitFor();
    const check = page.getByRole("region", { name: "Catch it next time" });
    await check.getByText(golden.prevention.summary).waitFor();
    assert.equal(await check.locator("li.fires").count(), 1);
    await checkContrast();
    await shot("proposal");
  });

  it("leads with the component, the consequence and one link to the deciding record", async () => {
    await reset(seeded);
    await openGolden("rita", "rita-pass");
    const { brief } = GOLDEN.review;
    await page.getByRole("heading", { level: 1, name: brief.component }).waitFor();
    const summary = page.getByRole("region", { name: "Summary of the incident" });
    for (const label of ["Cause confidence", "Advice confidence", "Strongest objection", "Settle first"]) await summary.getByText(label, { exact: true }).waitFor();
    await summary.getByText(brief.objection.text).waitFor();
    assert.equal(await summary.locator("figure").count(), 0, "the diff belongs below the decision");
    await checkContrast();
    await shot("decision");
    await summary.getByRole("button", { name: /Open the deciding record/ }).click();
    await page.getByRole("dialog").getByRole("heading", { name: `Evidence ${brief.decisive.evidence_id}` }).waitFor();
    await page.keyboard.press("Escape");
    await page.setViewportSize({ width: 390, height: 844 });
    assert.ok((await sideways()) <= 0, "the decision scrolls sideways on a narrow screen");
    await shot("decision");
  });

  it("challenges the fix from the keyboard and leaves the official decision alone", async () => {
    await reset(seeded);
    await openGolden("rita", "rita-pass");
    const before = await page.getByRole("region", { name: "Summary of the incident" }).innerText();
    const opener = page.getByRole("button", { name: "Challenge this fix" });
    await opener.focus();
    await page.keyboard.press("Enter");
    const bench = page.getByRole("dialog", { name: "Challenge this fix" });
    const official = bench.getByRole("region", { name: "Original decision, official" });
    const hypothetical = bench.getByRole("region", { name: "Without this source, hypothetical" });
    await official.waitFor();
    const officialText = await official.innerText();
    await bench.getByRole("radio").first().focus();
    for (const scenario of GOLDEN.challenge.scenarios) {
      await bench.getByRole("status").filter({ hasText: scenario.explanation.slice(0, 60) }).waitFor();
      await hypothetical.getByText({ withheld: "Change withheld", still_supported: "Change still proposed", cannot_assess: "Change could not be assessed" }[scenario.proposal]).waitFor();
      assert.equal(await official.innerText(), officialText, "the original side moved");
      await checkContrast();
      await shot(`challenge-${scenario.role}`);
      await page.keyboard.press("ArrowDown");
    }
    for (const forbidden of [/approve/i, /reject/i, /request/i, /report/i, /json/i]) assert.equal(await bench.getByRole("button", { name: forbidden }).count(), 0);
    await bench.getByText(/0 source reads and 0 model calls/).waitFor();
    await bench.getByRole("button", { name: /^Evidence E/ }).first().click();
    await page.getByRole("heading", { name: /^Evidence E/ }).waitFor();
    assert.equal((await dialogs()).length, 2, "the record opens above the comparison");
    await page.keyboard.press("Escape");
    for (let tries = 0; tries < 20 && (await dialogs()).length > 1; tries += 1) await page.waitForTimeout(50);
    assert.deepEqual(await dialogs(), ["Challenge this fix"], "Escape closes the record only");
    await page.setViewportSize({ width: 390, height: 844 });
    assert.ok((await sideways()) <= 0, "the comparison scrolls sideways on a narrow screen");
    await shot("challenge");
    await page.setViewportSize({ width: 1366, height: 768 });
    await bench.getByRole("button", { name: "Return to original" }).click();
    await bench.waitFor({ state: "hidden" });
    assert.equal(await page.getByRole("region", { name: "Summary of the incident" }).innerText(), before);
    assert.equal(await opener.evaluate((node) => node === document.activeElement), true, "focus returns to the button");
    const seen = await state();
    assert.equal(seen.writes, 0);
    assert.equal(seen.decided, null);
  });

  for (const [button, note, outcome, saved] of [
    ["Approve recommendation", "", "Recommendation approved", "approved"],
    ["Reject", "The owner has already reverted it", "Recommendation rejected", "rejected"],
    ["Request more evidence", "Which revision ran in the failing batch?", "More evidence requested", "more_requested"],
  ] as const) {
    it(`records “${button}” once and says what it means`, async () => {
      await reset(seeded);
      await openGolden("rita", "rita-pass");
      await page.getByRole("button", { name: button, exact: true }).click();
      const dialog = page.getByRole("dialog");
      await dialog.getByText(GOLDEN.review.subject.text).waitFor();
      const confirm = dialog.getByRole("button", { name: "Confirm decision" });
      if (note) {
        assert.equal(await confirm.isDisabled(), true);
        await dialog.getByRole("textbox").fill(note);
      }
      await checkContrast();
      await shot(`review-${saved}`);
      await confirm.click();
      await page.getByText(outcome).first().waitFor();
      if (saved === "approved") await page.getByText("does not confirm that the incident is resolved").waitFor();
      assert.equal(await page.getByRole("button", { name: button, exact: true }).count(), 0, "a decision is final");
      const seen = await state();
      assert.equal(seen.writes, 1);
      assert.equal(seen.decided?.decision_state, saved);
    });
  }

  it("explains a decision that someone else made first", async () => {
    await reset({ ...seeded, takenByOther: true });
    await openGolden("rita", "rita-pass");
    await page.getByRole("button", { name: "Approve recommendation" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Confirm decision" }).click();
    await page.getByRole("alert").filter({ hasText: "Your decision was not recorded" }).waitFor();
    await page.getByText("Recommendation rejected").first().waitFor();
    await shot("review-taken");
  });
});

describe("starting and following an investigation", () => {
  const seeded = { completed: true, installed: [QWEN8], active: QWEN8 };

  it("starts an investigation from a description in plain words", async () => {
    await reset(seeded);
    await page.goto(BASE);
    await signIn("rita", "rita-pass");
    await page.getByText("Watching parcel-hub").waitFor();
    await page.getByRole("button", { name: "Report a problem" }).click();
    const dialog = page.getByRole("dialog");
    const start = dialog.getByRole("button", { name: "Start investigation" });
    assert.equal(await start.isDisabled(), true);
    await dialog.getByLabel("What is wrong?").fill("The delivery dashboard still shows yesterday");
    await checkContrast();
    await shot("report-problem");
    await start.click();
    await page.getByRole("heading", { name: "Investigating" }).waitFor();
    await page.getByText("runs.list on stage_orders returned 2 records").waitFor();
  });

  it("shows how the failure travelled, what is known and every step", async () => {
    await reset(seeded);
    const golden = JSON.parse(readFileSync(join(here, "golden-package.json"), "utf8")) as {
      identity: { incident_id: string };
      investigation: { dependencies: { propagation: { component: string }[] } };
      observation: { severity: { factors: { name: string; finding: string }[] } };
    };
    await page.goto(`${BASE}/#/incidents/${golden.identity.incident_id}`);
    await signIn("rita", "rita-pass");
    await page.getByRole("heading", { name: "Confirmed by the records" }).waitFor();
    for (const factor of golden.observation.severity.factors) await page.getByText(factor.finding).first().waitFor();
    await page.getByRole("button", { name: "Impact", exact: true }).click();
    await page.getByRole("heading", { name: "How the failure travelled" }).waitFor();
    for (const passed of golden.investigation.dependencies.propagation) await page.getByText(passed.component).first().waitFor();
    await checkContrast();
    await shot("propagation");
    await page.getByRole("button", { name: "Steps", exact: true }).click();
    await page.getByText("4 of 4 steps").waitFor();
    await page.getByText("reads like an instruction").waitFor();
    await page.getByRole("button", { name: "Hypotheses", exact: true }).last().click();
    await page.getByText("1 of 4 steps").waitFor();
    await checkContrast();
    await shot("steps");
  });
});

describe("sign-in and account", () => {
  const seeded = { completed: true, installed: [QWEN8], active: QWEN8 };

  it("shows the demo hint only when the server offers one", async () => {
    await reset(seeded);
    await page.goto(BASE);
    await page.getByRole("button", { name: "Sign in" }).waitFor();
    assert.equal(await page.getByText(/Demo reviewer/).count(), 0);
    await reset({ ...seeded, demoHint: true });
    await page.reload();
    await page.getByText("Demo reviewer: rita / rita-pass").waitFor();
    await checkContrast();
    await shot("login-demo-hint");
  });

  it("says when sign-in is rate limited", async () => {
    await reset(seeded);
    await page.goto(BASE);
    for (let attempt = 0; attempt < 4; attempt += 1) await signIn("rita", "wrong");
    await page.getByText("Too many failed attempts. Wait a few minutes, then try again.").waitFor();
  });

  it("warns an administrator about a default password until it is changed", async () => {
    await reset({ ...seeded, defaultAdmin: true });
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByText("Default password in use").waitFor();
    await checkContrast();
    await shot("default-password-banner");
    await page.getByRole("link", { name: "Change it" }).click();
    await page.getByRole("heading", { name: "Change your password" }).waitFor();
    await page.getByLabel("Current password").fill("admin-pass");
    await page.getByLabel("New password", { exact: true }).fill("short");
    await page.getByLabel("Repeat the new password").fill("short");
    await page.getByRole("button", { name: "Change password" }).click();
    await page.getByRole("alert").filter({ hasText: "at least 10 characters" }).waitFor();
    await page.getByLabel("New password", { exact: true }).fill("a much better passphrase");
    await page.getByLabel("Repeat the new password").fill("a much better passphrase");
    await page.getByRole("button", { name: "Change password" }).click();
    await page.getByText("Your password was changed.").waitFor();
    assert.equal(await page.getByText("Default password in use").count(), 0);
    await checkContrast();
    await shot("account-changed");
  });

  it("returns to sign-in with an explanation when the session expires", async () => {
    await reset(seeded);
    await page.goto(BASE);
    await signIn("rita", "rita-pass");
    await page.getByRole("link", { name: "Account settings for rita" }).waitFor();
    await page.getByRole("link", { name: "Account settings for rita" }).click();
    await page.getByRole("heading", { name: "Change your password" }).waitFor();
    await fetch(`${BASE}/__expire`, { method: "POST" });
    await page.getByRole("link", { name: "Incidents" }).click();
    await page.getByText("You were signed out after a period without activity.").waitFor();
    await signIn("rita", "rita-pass");
    await page.getByRole("link", { name: "Account settings for rita" }).waitFor();
  });
});

describe("evaluation lock", () => {
  const locked = { locked: true, completed: true, installed: [QWEN8, QWEN4], active: QWEN8 };

  it("skips onboarding and shows the manager read-only", async () => {
    await reset(locked);
    await page.goto(BASE);
    await page.getByRole("button", { name: "Sign in" }).waitFor();
    assert.equal(await page.getByText("Welcome to Tracer").count(), 0);
    await signIn("admin", "admin-pass");
    await page.getByRole("button", { name: /locked for evaluation/ }).click();
    const menu = page.getByRole("menu");
    await menu.getByText("Locked for evaluation").waitFor();
    assert.equal(await menu.getByRole("menuitemradio", { name: new RegExp(QWEN4) }).getAttribute("aria-disabled"), "true");
    await menu.getByRole("menuitem", { name: "Manage models" }).click();
    await page.getByRole("heading", { name: "Models", exact: true }).waitFor();
    await page.getByText("Locked for evaluation").first().waitFor();
    assert.equal(await page.getByRole("button", { name: /^(Download|Set active|Test model|Test again|Delete)/ }).count(), 0);
    await shot("eval-locked");
  });

  it("rejects every change on the server even with a valid administrator session", async () => {
    await reset(locked);
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByRole("button", { name: /locked for evaluation/ }).waitFor();
    const attempts: [string, string, Record<string, unknown> | undefined][] = [
      ["POST", "/api/v1/models/active", { name: QWEN4 }],
      ["POST", "/api/v1/models/downloads", { name: "qwen3:14b-q4_K_M" }],
      ["POST", "/api/v1/models/verifications", { name: QWEN4 }],
      ["DELETE", `/api/v1/models/installed?name=${encodeURIComponent(QWEN4)}`, undefined],
      ["PUT", "/api/v1/setup/state", { step: 2, model_name: null }],
    ];
    for (const [method, path, data] of attempts) {
      const response = await page.request.fetch(`${BASE}${path}`, { method, data, headers: { "X-CSRF-Token": "csrf-admin" } });
      assert.equal(response.status(), 423, `${method} ${path}`);
    }
    assert.equal((await state()).active, QWEN8);
  });
});
