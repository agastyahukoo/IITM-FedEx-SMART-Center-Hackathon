import assert from "node:assert/strict";
import { after, afterEach, before, beforeEach, describe, it } from "node:test";
import { mkdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium, type Browser, type BrowserContext, type Page } from "playwright";
import { startFakeServer, type FakeServer } from "./fake-server.ts";

const here = dirname(fileURLToPath(import.meta.url));
const PORT = Number(process.env["E2E_PORT"] ?? 4179);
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

/** The welcome screen comes once, before the first account or the first sign-in of a new system. */
async function welcome(): Promise<void> {
  await page.getByRole("heading", { name: "Welcome to Tracer" }).waitFor();
  await page.getByRole("button", { name: "Get started" }).click();
}

async function signIn(user: string, password: string): Promise<void> {
  const username = page.getByLabel("Username");
  await username.or(page.getByRole("button", { name: "Get started" })).first().waitFor();
  if (!(await username.count())) await welcome();
  await page.getByLabel("Username").fill(user);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
}

const GROUP: Record<string, string> = { Code: "Change", "Risks & checks": "Change", Records: "Investigation", Timeline: "Investigation", Explanations: "Investigation", Impact: "Investigation" };

const section = (name: string) => page.getByRole("navigation", { name: GROUP[name] ? `${GROUP[name]} views` : "Investigation sections" }).getByRole("link", { name, exact: true });

async function openSection(name: string): Promise<void> {
  if (GROUP[name]) await page.getByRole("navigation", { name: "Investigation sections" }).getByRole("link", { name: GROUP[name], exact: true }).click();
  await section(name).click();
  await page.waitForFunction((title) => Array.from(document.querySelectorAll(".detail nav [aria-current=page], .sections [aria-current=page]")).some((link) => link.textContent === title), name);
}

const cited = () => page.locator(".summary .why .refs button");

async function showRecords(): Promise<void> {
  await page.locator(".summary .why .refs .count").click();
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
  page.setDefaultTimeout(Number(process.env["E2E_PATIENCE"] ?? 15000));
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

describe("Tracer's own window", () => {
  const asked = () => page.evaluate(() => (window as unknown as { asked: string[] }).asked.splice(0));
  const told = (detail: object) => page.evaluate((d) => window.dispatchEvent(new CustomEvent("tracer-window", { detail: d })), detail);

  it("draws no title bar in a browser", async () => {
    await page.goto(BASE);
    await page.getByRole("heading", { name: "Welcome to Tracer" }).waitFor();
    assert.equal(await page.getByRole("button", { name: "Minimise" }).count(), 0);
  });

  it("keeps the window buttons in the row that carries the page's name", async () => {
    await page.addInitScript(() => {
      const seen: string[] = [];
      Object.assign(window, { tracerWindow: true, asked: seen, open: (address: string) => void seen.push(address) });
    });
    await page.goto(BASE);
    await page.getByRole("heading", { name: "Welcome to Tracer" }).waitFor();
    assert.deepEqual(await asked(), ["/window/zoom/100"]);
    await page.mouse.click(300, 12);
    assert.deepEqual(await asked(), ["/window/drag"], "the top of the setup window moves it");
    await signIn("rita", "rita-pass");
    await page.getByRole("heading", { name: "Incidents", exact: true }).waitFor();
    assert.deepEqual(await asked(), ["/window/app"], "the window grows when the app itself appears");
    for (const modifiers of [["Shift"], ["ControlOrMeta"]] as const) {
      await page.getByRole("link", { name: "Settings", exact: true }).click({ modifiers: [...modifiers] });
      await page.getByRole("heading", { name: "Settings", exact: true }).waitFor();
      await page.getByRole("link", { name: "Incidents", exact: true }).click({ button: "middle" });
      await page.getByRole("heading", { name: "Incidents", exact: true }).waitFor();
    }
    assert.equal(context.pages().length, 1, "a link never opens a second window");
    assert.deepEqual(await asked(), []);
    await told({ maximised: false });
    for (const name of ["Minimise", "Maximise", "Close"]) await page.getByRole("button", { name, exact: true }).click();
    assert.deepEqual(await asked(), ["/window/minimise", "/window/maximise", "/window/close"]);
    await told({ maximised: true });
    await page.getByRole("button", { name: "Restore" }).waitFor();

    const row = (await page.locator(".top").boundingBox())!;
    const buttons = (await page.locator("#window header").boundingBox())!;
    assert.deepEqual([row.y, row.height], [buttons.y, buttons.height], "one row, not a second bar");
    const actions = (await page.locator(".top-actions").boundingBox())!;
    assert.ok(actions.x + actions.width <= buttons.x, "the page's own buttons stay clear of them");
    await page.mouse.click(row.x + row.width / 2, 20);
    assert.deepEqual(await asked(), ["/window/drag"]);
    await page.mouse.dblclick(row.x + row.width / 2, 20);
    assert.deepEqual(await asked(), ["/window/drag", "/window/maximise"]);
    await page.mouse.click(row.x + row.width / 2, row.height + 40);
    assert.deepEqual(await asked(), [], "the page itself does not move the window");

    for (const name of ["Add a folder of exports…", "Break the demo parcel hub"]) {
      await page.getByRole("button", { name: "Account menu for rita" }).click();
      if (name.startsWith("Break")) await shot("window-menu");
      await page.getByRole("menuitem", { name }).click();
    }
    assert.deepEqual(await asked(), ["/window/import", "/window/break"]);

    await told({ text: "The demo parcel hub runs normally again.", kind: "info" });
    await page.getByText("runs normally again").waitFor();
    await shot("window");
    await checkContrast();
    await page.getByRole("button", { name: "Dismiss message" }).click();
    assert.equal(await page.getByText("runs normally again").count(), 0);

    assert.equal(await page.evaluate(() => document.documentElement.scrollHeight <= window.innerHeight), true);
    const rail = (await page.locator(".rail").boundingBox())!;
    assert.equal(rail.y, 0, "the sidebar reaches the top of the window");
    await page.mouse.click(rail.width - 90, 4);
    assert.deepEqual(await asked(), ["/window/drag"], "the top of the sidebar moves the window too");
  });

  it("leaves the buttons and menus to macOS on a Mac", async () => {
    await page.addInitScript(() => {
      Object.defineProperty(navigator, "platform", { value: "MacIntel" });
      Object.assign(window, { tracerWindow: true, asked: [], open: () => undefined });
    });
    await page.goto(BASE);
    await signIn("rita", "rita-pass");
    await page.getByRole("heading", { name: "Incidents", exact: true }).waitFor();
    for (const name of ["Minimise", "Maximise", "Close"]) assert.equal(await page.getByRole("button", { name, exact: true }).count(), 0, name);
    await page.getByTitle("Search (⌘K)").waitFor();
    const hide = (await page.getByRole("button", { name: "Hide the sidebar" }).boundingBox())!;
    assert.ok(hide.x >= 80, "the window buttons of macOS take the corner");
    await page.getByRole("link", { name: "Settings", exact: true }).waitFor();
    await page.getByRole("button", { name: "Account menu for rita" }).click();
    assert.equal(await page.getByRole("menuitem", { name: "Quit Tracer" }).count(), 0, "a Mac has this in its menu bar");
    await page.keyboard.press("Escape");
    await page.keyboard.press("Meta+b");
    const show = (await page.getByRole("button", { name: "Show the sidebar" }).boundingBox())!;
    assert.deepEqual([show.x, show.y], [hide.x, hide.y], "the button stays where it was");
    assert.equal(await page.locator(".rail").isVisible(), false, "on a Mac the whole sidebar goes away");
    const title = (await page.getByRole("heading", { name: "Incidents", exact: true }).boundingBox())!;
    assert.ok(title.x >= show.x + show.width, "the page's name stays clear of the button");
    await shot("window-mac-folded");
    await page.keyboard.press("Meta+=");
    assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue("--lights")), "76px", "the room for them keeps its size on the screen");
    await page.keyboard.press("Meta+0");
    await page.keyboard.press("Meta+b");
    await told({ text: "The demo parcel hub runs normally again.", kind: "info" });
    await page.getByText("runs normally again").waitFor();
    await checkContrast();
    await shot("window-mac");
  });
});

describe("the look and the notifications", () => {
  const desktop = async () => {
    await page.addInitScript(() => {
      const seen: string[] = [];
      Object.assign(window, { tracerWindow: true, asked: seen, open: (address: string) => void seen.push(address) });
    });
  };
  const asked = () => page.evaluate(() => (window as unknown as { asked: string[] }).asked.splice(0));
  const style = (name: string) => page.evaluate((n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim(), name);

  it("changes the accent, the background, the corners and the size, and keeps them", async () => {
    await desktop();
    await reset({ completed: true });
    await page.goto(`${BASE}/#/account/appearance`);
    await signIn("rita", "rita-pass");
    await page.getByRole("heading", { name: "Appearance" }).waitFor();
    await checkContrast();
    await shot("settings-appearance");
    await page.getByRole("button", { name: "Orange" }).click();
    for (const [group, choice] of [["Background", "Black"], ["Corners", "Round"], ["Animations", "Off"], ["Text size", "Large"]] as const) await page.getByRole("group", { name: group }).getByRole("button", { name: choice }).click();
    await asked();
    await page.getByRole("button", { name: "Larger" }).click();
    await page.keyboard.press("Control+=");
    assert.deepEqual(await asked(), ["/window/zoom/110", "/window/zoom/125"]);
    await page.getByText("125%").waitFor();
    await checkContrast();
    await shot("settings-appearance-changed");
    await page.reload();
    await page.getByRole("heading", { name: "Appearance" }).waitFor();
    assert.deepEqual(await asked(), ["/window/zoom/125", "/window/app"]);
    assert.deepEqual([await style("--select"), await style("--canvas"), await style("--radius")], ["#f08c2e", "#0c0c0c", "15px"]);
    await page.getByLabel("Your own colour").fill("#00ccaa");
    assert.equal(await style("--on-select"), "#111111", "words on a light accent are dark");
    await page.getByRole("button", { name: "Back to the usual look" }).click();
    assert.equal(await style("--select"), "#1f6fee");
    for (const shade of ["Soft grey", "Black"]) {
      await page.getByRole("button", { name: shade }).click();
      for (const place of ["/", "/models", "/account/about", "/account"]) {
        await page.goto(`${BASE}/#${place}`);
        await page.getByRole("heading").first().waitFor();
        await checkContrast();
      }
      await page.goto(`${BASE}/#/account/appearance`);
    }
  });

  it("asks Windows or macOS to tell a person who is elsewhere that a report is ready", async () => {
    await desktop();
    await reset({ inbox: true, completed: true });
    await page.goto(`${BASE}/#/account/notifications`);
    await signIn("rita", "rita-pass");
    await page.getByRole("switch", { name: "A report is ready" }).waitFor();
    assert.equal(await page.getByRole("heading", { name: "For your team" }).count(), 0, "channels belong to an administrator");
    await asked();
    await page.getByRole("button", { name: "Send a test" }).click();
    assert.match((await asked())[0]!, /^\/window\/notify\?title=Tracer/);
    await shot("settings-desktop-notices");

    let status = "investigating";
    await page.route("**/api/v1/incidents/page?*", async (route) => {
      const response = await route.fetch();
      const found = (await response.json()) as { items: { incident_id: string; status: string }[] };
      found.items[0]!.status = status;
      await route.fulfill({ response, json: found });
    });
    await page.reload();
    await page.getByRole("navigation", { name: "Recent incidents" }).waitFor();
    await page.evaluate(() => void (document.hasFocus = () => false));
    status = "complete";
    await page.waitForFunction(() => (window as unknown as { asked: string[] }).asked.some((a) => a.startsWith("/window/notify")));
    const sent = new URL((await asked()).find((a) => a.startsWith("/window/notify"))!, BASE).searchParams;
    assert.equal(sent.get("title"), "A report is ready");
    await page.evaluate((open) => window.dispatchEvent(new CustomEvent("tracer-window", { detail: { open } })), sent.get("open"));
    await page.waitForFunction((open) => location.hash === `#${open}`, sent.get("open"));
    await page.unrouteAll({ behavior: "wait" });
  });
});

describe("the setup demo", () => {
  it("shows the whole first setup again and changes nothing", async () => {
    await reset({ completed: true, installed: [QWEN8], active: QWEN8, noAgents: true });
    await page.goto(`${BASE}/#/account/setup`);
    await signIn("admin", "admin-pass");
    const before = await state();
    await page.getByRole("link", { name: "Start the demo" }).click();
    await welcome();
    await page.getByRole("heading", { name: "Create your account" }).waitFor();
    await checkContrast();
    await shot("demo-account");
    await page.getByRole("button", { name: "Create account" }).click();
    await page.getByRole("button", { name: /^Claude/ }).click();
    await page.getByRole("button", { name: "Connect Claude Code" }).click();
    await page.getByRole("button", { name: "Use Claude Sonnet" }).waitFor();
    await page.getByRole("button", { name: "Back" }).click();
    await page.getByRole("button", { name: /On this computer/ }).click();
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("heading", { name: "Downloading Qwen3 8B" }).waitFor();
    await shot("demo-download");
    await page.getByRole("heading", { name: "Qwen3 8B is ready" }).waitFor({ timeout: 15000 });
    await page.getByRole("button", { name: "Use this model" }).click();
    await page.getByRole("button", { name: "Create reviewer" }).click();
    await page.getByRole("button", { name: "Go to Tracer" }).click();
    await page.getByRole("heading", { name: "Show the first setup again" }).waitFor();
    assert.deepEqual(await state(), before);
    await page.getByRole("link", { name: "Models", exact: true }).click();
    await page.getByRole("region", { name: "Active model" }).getByText(QWEN8).waitFor();
  });

  it("can be left at any moment, and is not offered to a reviewer", async () => {
    await reset({ completed: true });
    await page.goto(`${BASE}/#/setup-demo`);
    await signIn("admin", "admin-pass");
    await page.getByRole("button", { name: "Leave" }).click();
    await page.getByRole("heading", { name: "Show the first setup again" }).waitFor();
    await page.getByRole("button", { name: /Account menu/ }).click();
    await page.getByRole("menuitem", { name: "Sign out" }).click();
    await signIn("rita", "rita-pass");
    await page.goto(`${BASE}/#/setup-demo`);
    await page.getByRole("heading", { name: "Incidents", exact: true }).waitFor();
  });
});

describe("first-run onboarding", () => {
  it("creates the first account only from the address that Tracer's own window opens", async () => {
    const setupToken = "only-the-window-knows-this";
    await reset({ setupToken, noEngine: true });
    await page.goto(BASE);
    await welcome();
    await page.getByText("Open Tracer from its own window").waitFor();
    assert.equal(await page.getByRole("textbox").count(), 0);
    await page.goto(`${BASE}/#/start/${setupToken}`);
    await page.reload();
    await page.getByRole("heading", { name: "Create your account" }).waitFor();
    await checkContrast();
    const create = page.getByRole("button", { name: "Create account" });
    await page.getByLabel("Password", { exact: true }).fill("my admin pass");
    await page.getByLabel("Repeat the password").fill("my admin pass");
    await create.click();
    await page.getByRole("alert").getByText("must not contain the username").waitFor();
    await page.getByLabel("Password", { exact: true }).fill("correct horse 9");
    await create.click();
    await page.getByRole("alert").getByText("do not match").waitFor();
    await page.getByLabel("Repeat the password").fill("correct horse 9");
    await create.click();
    await page.getByRole("heading", { name: "Choose your AI" }).waitFor();
    assert.doesNotMatch(page.url(), new RegExp(setupToken));
    await page.getByRole("button", { name: /On this computer/ }).click();
    await page.getByText("Ollama is missing").waitFor();
    assert.equal(await page.getByRole("button", { name: "Continue" }).isDisabled(), true);
    await checkContrast();
    await page.getByRole("button", { name: "Back" }).click();
    await page.getByRole("button", { name: /Rules only/ }).click();
    await page.getByRole("heading", { name: "Create the first reviewer" }).waitFor();
  });

  it("walks an administrator from the kind of AI to the sample incident", async () => {
    await page.goto(BASE);
    await shot("0-welcome");
    await welcome();
    await page.getByLabel("Username").waitFor();
    await shot("0-sign-in");
    await checkContrast();
    await signIn("admin", "admin-pass");

    await page.getByRole("heading", { name: "Choose your AI" }).waitFor();
    assert.equal(await page.locator('[aria-current="step"]').innerText().then((text) => text.replace(/\s+/g, " ")), "2 AI");
    await page.getByText("Your PC can run mid-size models on its GPU.").waitFor();
    await page.getByRole("button", { name: /On this computer.*Recommended.*Qwen3 8B runs well here/ }).waitFor();
    for (const name of [/^Claude.*Your Claude plan works here/, /^OpenAI.*ChatGPT plan or an API key/, /Ollama Cloud.*Needs an API key/, /model server/, /Rules only/]) await page.getByRole("button", { name }).waitFor();
    const [circle, digit] = await page.locator('[aria-current="step"] i').evaluate((i) => {
      const range = document.createRange();
      range.selectNodeContents(i);
      return [i.getBoundingClientRect(), range.getBoundingClientRect()].map((b) => [b.x + b.width / 2, b.y + b.height / 2]);
    });
    assert.ok(Math.abs(circle![0]! - digit![0]!) < 0.6 && Math.abs(circle![1]! - digit![1]!) < 0.6, "the number sits in the middle of its circle");
    await shot("1-kind");
    await checkContrast();
    await page.getByRole("button", { name: /On this computer/ }).click();

    await page.getByRole("heading", { name: "Choose a model" }).waitFor();
    assert.equal(await page.getByRole("radio", { name: /Qwen3 8B/ }).isChecked(), true);
    await page.getByRole("group", { name: "Recommended" }).waitFor();
    await page.getByRole("group", { name: "Also fits" }).getByText("DeepSeek-R1 8B").waitFor();
    await page.getByText(/thinking model/).waitFor();
    await page.getByRole("img", { name: "Qwen logo" }).first().waitFor();
    await page.getByRole("group", { name: "Recommended" }).getByText(/5.2 GB download, about 7 min at 100 Mbit\/s/).first().waitFor();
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
    await page.getByRole("button", { name: /On this computer/ }).click();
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
    await page.getByRole("button", { name: /On this computer/ }).click();
    await page.getByRole("radio", { name: /Qwen3 8B/ }).waitFor();
    await page.getByText("Already on this computer.").waitFor();
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByText("Already on this machine, so nothing was downloaded.").waitFor();
    await page.getByRole("heading", { name: "Qwen3 8B is ready" }).waitFor();
    await shot("3d-model-present");
  });

  it("names the failed check and offers a way forward", async () => {
    await reset({ failVerification: true, installed: [QWEN8] });
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByRole("button", { name: /On this computer/ }).click();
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
    await page.getByRole("button", { name: /On this computer/ }).click();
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
    await shot("1b-no-gpu");
    await checkContrast();
    await page.getByRole("button", { name: /On this computer/ }).click();
    assert.equal(await page.getByRole("radio", { name: /Qwen3 4B/ }).isChecked(), true);
  });

  it("warns when the disk is too small", async () => {
    await reset({ smallDisk: true });
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByText("Your PC can run mid-size models on its GPU.").waitFor();
    await page.getByRole("button", { name: /On this computer/ }).click();
    assert.equal(await page.getByText("Not enough disk space", { exact: true }).count(), 0, "a smaller model still fits");
    assert.equal(await page.getByRole("radio", { name: /Qwen3 4B/ }).isChecked(), true);
    await page.getByRole("button", { name: /too large/ }).click();
    await page.getByText(/Not enough disk space: needs about 5.5 GB, and 3.0 GB is free/).first().waitFor();
    await shot("2c-disk-short");
    await checkContrast();
  });

  it("uses the person's own Claude Code after one agreement and a test", async () => {
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByRole("button", { name: /^Claude/ }).click();
    await page.getByRole("heading", { name: "Connect Claude" }).waitFor();
    await page.getByText(/sends evidence of new investigations to Anthropic/).waitFor();
    await checkContrast();
    await page.getByRole("button", { name: "Connect Claude Code" }).click();
    await page.getByRole("button", { name: "Use Claude Sonnet" }).click();
    await page.getByRole("heading", { name: "Create the first reviewer" }).waitFor();
    assert.equal((await state()).active, "sonnet");
  });

  it("shows how to install an assistant that is missing", async () => {
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByRole("button", { name: /^OpenAI/ }).click();
    await page.getByRole("heading", { name: "Connect OpenAI" }).waitFor();
    await page.getByRole("button", { name: /Your ChatGPT plan/ }).click();
    assert.equal(await page.getByRole("link", { name: /Codex/ }).getAttribute("href"), "https://example.org/codex");
    await checkContrast();
  });

  it("adds a model server, and allows its domain in the same step", async () => {
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByRole("button", { name: /model server/ }).click();
    await page.getByLabel("Address").fill("https://gpu.lab.example");
    await page.getByRole("button", { name: "Add server" }).click();
    await page.getByText("gpu.lab.example is not an allowed domain").waitFor();
    await checkContrast();
    await page.getByRole("button", { name: "Allow gpu.lab.example and add" }).click();
    await page.getByRole("button", { name: "Use qwen3-30b" }).click();
    await page.getByRole("heading", { name: "Create the first reviewer" }).waitFor();
    assert.equal((await state()).active, "qwen3-30b");
  });

  it("works from the keyboard and fits a narrow screen at every step", async () => {
    await context.close();
    await open({ width: 390, height: 844 });
    await reset({ installed: [QWEN8] });
    await page.goto(BASE);
    await page.getByRole("heading", { name: "Welcome to Tracer" }).waitFor();
    assert.ok((await sideways()) <= 0, "the welcome scrolls sideways");
    await page.keyboard.press("Enter");
    await page.getByLabel("Username").focus();
    await page.keyboard.type("admin");
    await page.keyboard.press("Tab");
    await page.keyboard.type("admin-pass");
    await page.keyboard.press("Enter");
    await page.getByText("Your PC can run mid-size models on its GPU.").waitFor();
    assert.equal(await page.evaluate(() => document.activeElement?.textContent), "Choose your AI");
    assert.ok((await sideways()) <= 0, "the first step scrolls sideways");
    await shot("narrow-1-kind");
    await page.getByRole("button", { name: /On this computer/ }).focus();
    await page.keyboard.press("Enter");
    await page.getByRole("heading", { name: "Choose a model" }).waitFor();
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

  it("finishes without a model when the administrator chooses rules only", async () => {
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByText("Your PC can run mid-size models on its GPU.").waitFor();
    await page.getByRole("button", { name: /Rules only/ }).click();
    await page.getByLabel("Reviewer username").fill("maya");
    await page.getByLabel("Password", { exact: true }).fill("a long enough password");
    await page.getByLabel("Repeat the password").fill("a long enough password");
    await page.getByRole("button", { name: "Create reviewer" }).click();
    await page.getByRole("heading", { name: "Setup is complete" }).waitFor();
    await page.getByText("Rules only").waitFor();
    await checkContrast();
    await shot("4c-rules-only");
    await page.getByRole("button", { name: "Run the sample incident" }).click();
    await page.getByRole("heading", { name: "Investigating" }).waitFor();
    const seen = await state();
    assert.equal(seen.setup.completed, true);
    assert.equal(seen.active, null);
    assert.deepEqual(seen.installed, []);
  });

  it("disables downloads and says why when offline", async () => {
    await reset({ offline: true });
    await page.goto(BASE);
    await welcome();
    await page.getByText("Offline mode").waitFor();
    await signIn("admin", "admin-pass");
    await page.getByText("Your PC can run mid-size models on its GPU.").waitFor();
    await page.getByRole("button", { name: /On this computer/ }).click();
    await page.getByText("No model can be used yet").waitFor();
    assert.equal(await page.getByRole("radio", { name: /Qwen3 8B/ }).isDisabled(), true);
    await page.getByText("Downloads are off while offline, so this model cannot be fetched.").first().waitFor();
    assert.equal(await page.getByRole("button", { name: "Continue" }).isDisabled(), true);
    await shot("2d-offline");
    await checkContrast();
  });
});

describe("model store", () => {
  const seeded = { completed: true, installed: [QWEN8, QWEN4], active: QWEN8 };
  const card = (name: string) => page.getByRole("article", { name });
  const mine = (name: string) => page.getByRole("region", { name: "On this computer" }).getByRole("listitem", { name });
  const openStore = async () => {
    await page.goto(`${BASE}/#/models`);
    await signIn("admin", "admin-pass");
    await page.getByRole("heading", { name: "Models", exact: true }).waitFor();
  };

  it("tests and switches to another model in one step, then deletes the old one", async () => {
    await reset(seeded);
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByRole("button", { name: /Active model qwen3:8b/ }).click();
    await page.getByRole("menuitem", { name: "Manage models" }).click();
    await page.getByRole("region", { name: "Active model" }).getByText(QWEN8).waitFor();
    await checkContrast();
    await shot("store");
    await mine("Qwen3 4B").getByRole("button", { name: "Use Qwen3 4B" }).click();
    await mine("Qwen3 4B").getByText("Testing").waitFor();
    await page.getByRole("region", { name: "Active model" }).getByText(QWEN4).waitFor();
    assert.equal((await state()).active, QWEN4);

    await mine("Qwen3 8B").getByRole("button", { name: "Qwen3 8B", exact: true }).click();
    const sheet = page.getByRole("dialog");
    await sheet.getByText("Licence").waitFor();
    await checkContrast();
    await shot("store-model");
    await sheet.getByRole("button", { name: "Delete Qwen3 8B" }).click();
    await page.getByRole("alertdialog").getByText("Delete Qwen3 8B?").waitFor();
    await page.getByRole("button", { name: "Delete model" }).click();
    await page.getByRole("alertdialog").waitFor({ state: "hidden" });
    assert.deepEqual((await state()).installed, [QWEN4]);
  });

  it("gets a model with its progress in the button", async () => {
    await reset(seeded);
    await openStore();
    await card("Llama 3.1 8B").getByRole("button", { name: "Get Llama 3.1 8B" }).click();
    await page.getByRole("region", { name: "On this computer" }).getByRole("progressbar").waitFor();
    await shot("store-download");
    await mine("Llama 3.1 8B").getByRole("button", { name: "Use Llama 3.1 8B" }).waitFor();
    assert.ok((await state()).installed.some((name) => name.startsWith("llama3.1")));
  });

  it("gives the memory of a loaded model back", async () => {
    await reset(seeded);
    await openStore();
    await mine("Qwen3 8B").getByText("5.9 GB in memory").waitFor();
    await page.getByRole("region", { name: "Active model" }).getByRole("button", { name: /Eject/ }).click();
    await page.getByText("Qwen3 8B was ejected. 5.9 GB of memory is free again.").waitFor();
    await mine("Qwen3 8B").getByText("in memory").waitFor({ state: "hidden" });
    assert.equal(await page.getByRole("button", { name: /Eject/ }).count(), 0);
    await mine("Qwen3 8B").getByText("In use").waitFor();
  });

  it("searches every library from one window, with filters", async () => {
    await reset(seeded);
    await openStore();
    await page.getByRole("button", { name: "Search for a model" }).click();
    const finder = page.getByRole("dialog", { name: "Find a model" });
    const results = finder.getByRole("list", { name: "Search results" });
    const details = finder.getByRole("region", { name: "Chosen model" });
    await results.getByText("gpt-oss").waitFor();
    await checkContrast();
    await shot("finder");
    await finder.getByLabel("Search models").fill("phi");
    await results.getByText("gpt-oss").waitFor({ state: "hidden" });
    await results.getByRole("button", { name: /phi4 Ollama/ }).click();
    await details.getByText("Phi-4 is an open model from Microsoft.").waitFor();
    await details.getByText("Best for this computer").waitFor();
    assert.match(await details.getByRole("listitem").first().innerText(), /14b/, "the largest version that fits comes first");
    await checkContrast();
    await shot("store-search");
    await page.keyboard.press("Tab");
    await finder.getByLabel("Search models").press("ArrowDown");
    await details.getByRole("heading", { name: "bartowski/Phi-4-mini-GGUF" }).waitFor();
    await finder.getByRole("button", { name: "Ollama", exact: true }).click();
    await results.getByText("bartowski/Phi-4-mini-GGUF").waitFor({ state: "hidden" });
    await finder.getByLabel("Search models").fill("kimi");
    await finder.getByText("No model matches.").waitFor();
    await finder.getByRole("button", { name: "Show every size and library" }).click();
    await results.getByText("kimi-k2").waitFor();
    await finder.getByLabel("Size").selectOption("Up to 4B");
    await results.getByText("kimi-k2").waitFor({ state: "hidden" });
    await page.keyboard.press("Escape");
    await finder.waitFor({ state: "hidden" });
  });

  it("explains that downloads are off when the system is offline", async () => {
    await reset({ ...seeded, offline: true });
    await openStore();
    await page.getByText("Offline mode").first().waitFor();
    assert.equal(await card("Llama 3.1 8B").getByRole("button", { name: "Get Llama 3.1 8B" }).isDisabled(), true);
    await shot("store-offline");
  });

  it("explains a model that fails its test and keeps the active one", async () => {
    await reset({ ...seeded, failVerification: true });
    await openStore();
    await mine("Qwen3 4B").getByRole("button", { name: "Use Qwen3 4B" }).click();
    await page.getByRole("dialog").getByText("The test did not pass").waitFor();
    assert.equal((await state()).active, QWEN8);
    await checkContrast();
  });

  it("switches between tested models from the side menu", async () => {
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
    assert.equal(await page.getByRole("button", { name: /^(Get|Use|Delete)/ }).count(), 0);
    await shot("reviewer-readonly");
  });
});

describe("the model engine, services and settings", () => {
  const seeded = { completed: true, installed: [QWEN8], active: QWEN8 };

  it("offers Ollama when it is missing and starts it when it is only stopped", async () => {
    await reset({ completed: true, noEngine: true });
    await page.goto(`${BASE}/#/models`);
    await signIn("admin", "admin-pass");
    await page.getByText("Ollama is missing").waitFor();
    assert.equal(await page.getByRole("link", { name: "Get Ollama" }).getAttribute("href"), "https://example.org/ollama");
    assert.equal(await page.getByRole("alert").count(), 0, "a missing engine is a step to take, not an error");
    await checkContrast();
    await shot("engine-missing");
    await reset({ ...seeded, stoppedEngine: true });
    await page.reload();
    await page.getByRole("button", { name: "Start it" }).click();
    await page.getByRole("button", { name: "Start it" }).waitFor({ state: "hidden" });
    await page.getByRole("region", { name: "On this computer" }).getByRole("listitem", { name: "Qwen3 8B" }).getByText("In use").waitFor();
  });

  it("waits for a model service that starts after the page", async () => {
    await reset({ lateRequests: 12 });
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByText("Looking at this computer").waitFor();
    assert.equal(await page.getByRole("alert").count(), 0);
    await page.getByText("Your PC can run mid-size models on its GPU.").waitFor();
    await reset({ ...seeded, lateRequests: 12 });
    await page.goto(`${BASE}/#/models`);
    await page.reload();
    await page.getByRole("region", { name: "On this computer" }).getByRole("listitem", { name: "Qwen3 8B" }).waitFor();
    assert.equal(await page.getByRole("alert").count(), 0);
  });

  it("connects an online service only with a key, and says what it receives", async () => {
    await reset(seeded);
    await page.goto(`${BASE}/#/models`);
    await signIn("admin", "admin-pass");
    await page.getByRole("button", { name: /^Claude/ }).waitFor();
    assert.equal(await page.getByRole("button", { name: /Claude|OpenAI|Codex/ }).count(), 2, "one entry for each company");
    await page.getByRole("button", { name: /^Claude/ }).click();
    const sheet = page.getByRole("dialog");
    await sheet.getByText("No key is needed").waitFor();
    await checkContrast();
    await shot("service-plan");
    await sheet.getByRole("button", { name: /^API key/ }).click();
    await sheet.getByText(/evidence of new investigations.*masked/).waitFor();
    await sheet.getByText("api.anthropic.com").waitFor();
    await sheet.getByRole("textbox", { name: "API key" }).fill("short");
    await sheet.getByRole("button", { name: "Connect" }).click();
    await sheet.getByText("does not look like a complete key").waitFor();
    await checkContrast();
    await shot("service-connect");
    await sheet.getByRole("textbox", { name: "API key" }).fill("sk-example-000000000000000000004f2a");
    await sheet.getByRole("button", { name: "Connect" }).click();
    await sheet.getByRole("button", { name: "Use Claude Opus 5.6" }).waitFor();
    assert.equal(await page.getByText("sk-example").count(), 0);
    await sheet.getByRole("button", { name: "Use Claude Opus 5.6" }).click();
    await page.getByRole("button", { name: /Active model claude-opus-5-6/, includeHidden: true }).waitFor({ state: "attached" });
    await page.keyboard.press("Escape");
    await page.getByRole("region", { name: "Active model" }).getByText(/api\.anthropic\.com/).waitFor();
    await checkContrast();
    await shot("service-active");
  });

  it("lists every service and domain in the settings and lets an administrator change them", async () => {
    await reset({ ...seeded, connected: ["openai"] });
    await page.goto(BASE);
    await signIn("admin", "admin-pass");
    await page.getByRole("link", { name: "Settings", exact: true }).click();
    await page.getByRole("navigation", { name: "Settings" }).getByRole("link", { name: "Network" }).click();
    const list = page.getByRole("list", { name: "Allowed services" });
    for (const host of ["registry.ollama.ai", "huggingface.co", "api.anthropic.com", "api.openai.com"]) await list.getByText(host, { exact: true }).waitFor();
    assert.equal(await list.getByRole("switch", { name: "Allow Claude" }).isDisabled(), true);
    const openai = list.getByRole("switch", { name: "Allow OpenAI" });
    assert.equal(await openai.getAttribute("aria-checked"), "true");
    await openai.click();
    await page.getByText("Recent changes").click();
    await page.getByText("OpenAI: stopped by admin").waitFor();
    assert.equal(await openai.getAttribute("aria-checked"), "false");
    await list.getByRole("switch", { name: "Allow Model downloads" }).click();
    await page.getByText("Model downloads: stopped by admin").waitFor();

    const domains = page.getByRole("list", { name: "Allowed domains" });
    await domains.getByText("models.corp.example").waitFor();
    assert.equal(await domains.getByRole("button").count(), 0, "a domain from the configuration is fixed");
    await page.getByLabel("Domain", { exact: true }).fill("nonsense");
    await page.getByRole("button", { name: "Allow", exact: true }).click();
    await page.getByRole("alert").getByText("Write a domain such as").waitFor();
    await page.getByLabel("Domain", { exact: true }).fill("*.inference.example.com");
    await page.getByLabel("Note", { exact: true }).fill("GPU cluster");
    await page.getByRole("button", { name: "Allow", exact: true }).click();
    await domains.getByText("GPU cluster · added by admin").waitFor();
    await checkContrast();
    await shot("settings-network");
    await domains.getByRole("button", { name: "Stop allowing *.inference.example.com" }).click();
    await domains.getByText("GPU cluster").waitFor({ state: "hidden" });
    await page.goto(`${BASE}/#/models`);
    await page.getByRole("button", { name: "Get Llama 3.1 8B" }).waitFor();
    await page.getByRole("button", { name: "Get Llama 3.1 8B" }).click();
    await page.getByRole("dialog").getByText("Model downloads are turned off in Settings.").waitFor();
  });

  it("fits a phone in the store and in every settings page", async () => {
    await context.close();
    await open({ width: 390, height: 844 });
    await reset(seeded);
    await page.goto(`${BASE}/#/models`);
    await signIn("admin", "admin-pass");
    await page.getByRole("region", { name: "On this computer" }).getByRole("listitem", { name: "Qwen3 8B" }).waitFor();
    assert.ok((await sideways()) <= 0, "the store scrolls sideways");
    await shot("narrow-store");
    for (const [path, title] of [["", "Change your password"], ["/appearance", "Appearance"], ["/tools", "Connected tools"], ["/network", "Allowed domains"], ["/notifications", "Add a channel"], ["/setup", "Show the first setup again"], ["/about", "Tracer"]] as const) {
      await page.goto(`${BASE}/#/account${path}`);
      await page.getByRole("heading", { name: title }).waitFor();
      assert.ok((await sideways()) <= 0, `${title} scrolls sideways`);
      await shot(`narrow-settings${path.replace("/", "-")}`);
    }
  });

  it("adds a notification channel and shows its secret once", async () => {
    await reset(seeded);
    await page.goto(`${BASE}/#/account/notifications`);
    await signIn("admin", "admin-pass");
    await page.getByRole("button", { name: "Webhook", exact: true }).click();
    await page.getByLabel("Webhook address").fill("https://tickets.example.com/hook");
    await page.getByLabel("Name", { exact: true }).fill("Tickets");
    await page.getByRole("button", { name: "Add", exact: true }).click();
    await page.getByText("an-example-secret").waitFor();
    const list = page.getByRole("list", { name: "Notification channels" });
    await list.getByText("Nothing sent yet").waitFor();
    await list.getByRole("button", { name: "Test" }).click();
    await list.getByText(/Last message arrived/).waitFor();
    await checkContrast();
    await shot("settings-notifications");
    await list.getByRole("button", { name: "Remove Tickets" }).click();
    await list.waitFor({ state: "hidden" });
  });

  it("gives Claude Code and Codex a read-only way in", async () => {
    await reset(seeded);
    await page.goto(`${BASE}/#/account/tools`);
    await signIn("rita", "rita-pass");
    await page.getByLabel("Name", { exact: true }).fill("My laptop");
    await page.getByRole("button", { name: "Create access" }).click();
    await page.getByText(`claude mcp add --transport http tracer ${BASE}/api/v1/mcp --header "Authorization: Bearer trc_example"`).waitFor();
    await page.getByText(/codex mcp add tracer/).waitFor();
    await checkContrast();
    await shot("settings-tools");
    await page.getByRole("button", { name: "Remove My laptop" }).click();
    await page.getByRole("list", { name: "Access tokens" }).waitFor({ state: "hidden" });
  });

  it("keeps the network settings away from a reviewer", async () => {
    await reset(seeded);
    await page.goto(`${BASE}/#/account/network`);
    await signIn("rita", "rita-pass");
    await page.getByRole("heading", { name: "Change your password" }).waitFor();
    assert.equal(await page.getByRole("link", { name: "Network" }).count(), 0);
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
    await page.goto(`${BASE}/#/incidents/${golden.identity.incident_id}/usage`);
    await signIn("rita", "rita-pass");
    await page.getByRole("heading", { name: "Written summary" }).waitFor();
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
    await showRecords();
    const chips = await cited().allInnerTexts();
    const shown = new Map(golden.evidence.records.map((r) => [r.evidence_id, r.source_type]));
    assert.ok(chips.length > 3 && chips.every((c) => !["alert", "freshness_sample"].includes(shown.get(c) ?? "") && !c.startsWith("D")), chips.join());
    assert.ok(chips.some((c) => shown.get(c) === "schema_snapshot"), chips.join());
    await page.getByRole("button", { name: "Risks and checks" }).click();
    for (const title of ["Look at before acting", "Look at after acting", "Would receive the change", "Risks", "Validation plan · not executed", "Stop conditions", "Rollback", "Catch it next time"])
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
    const key = page.getByRole("list", { name: "Key facts" });
    for (const fact of ["Real incident", /late|delay/i, /affected, \d+ at risk/]) await key.getByText(fact).first().waitFor();
    assert.ok((await summary.getByText(/confidence/).count()) >= 2, "the cause and the advice are both graded");
    for (const label of ["Strongest objection", "Settle first"]) await summary.getByText(label, { exact: true }).waitFor();
    await summary.getByText(brief.objection.text).waitFor();
    assert.equal(await summary.locator("figure").count(), 1, "the change stands beside the cause");
    await checkContrast();
    await shot("decision");
    await summary.getByRole("button", { name: /Open the deciding record/ }).click();
    await page.getByRole("dialog").getByRole("heading", { name: `Evidence ${brief.decisive.evidence_id}` }).waitFor();
    await page.keyboard.press("Escape");
    await page.setViewportSize({ width: 390, height: 844 });
    assert.ok((await sideways()) <= 0, "the decision scrolls sideways on a narrow screen");
    await shot("decision");
  });

  it("puts the whole decision in the first view of a laptop screen", async () => {
    await reset(seeded);
    await openGolden("rita", "rita-pass");
    const height = page.viewportSize()?.height ?? 0;
    const bar = await page.getByRole("button", { name: "Approve recommendation" }).boundingBox();
    assert.ok(bar && bar.y + bar.height <= height, "the decision is out of view");
    for (const item of [
      page.getByRole("heading", { level: 1 }),
      page.locator(".top .sev"),
      page.getByRole("list", { name: "Key facts" }),
      page.getByRole("heading", { name: "Why it failed" }),
      page.getByRole("heading", { name: "Before you decide" }),
      page.locator(".summary .diff .add").first(),
    ]) {
      const box = await item.boundingBox();
      assert.ok(box && box.y >= 0 && box.y + box.height <= bar.y, `${await item.innerText()} is below the first view`);
    }
  });

  it("keeps every section on its own address, readable and inside the page", async () => {
    await reset(seeded);
    await openGolden("rita", "rita-pass");
    const id = GOLDEN.identity.incident_id;
    const sizes = [{ width: 1366, height: 768 }, { width: 683, height: 384 }, { width: 390, height: 844 }];
    for (const name of ["Overview", "Code", "Risks & checks", "Records", "Timeline", "Explanations", "Impact", "AI & activity"]) {
      await openSection(name);
      for (const size of sizes) {
        await page.setViewportSize(size);
        assert.ok((await sideways()) <= 0, `${name} scrolls sideways at ${size.width}px`);
      }
      await checkContrast();
      await page.setViewportSize(sizes[0]!);
      await shot(`section-${name.toLowerCase().replaceAll(/[^a-z]+/g, "-")}`);
    }
    await page.goto(`${BASE}/#/incidents/${id}/evidence`);
    await page.reload();
    await page.getByRole("heading", { name: "Source records" }).waitFor();
    assert.equal(await section("Records").getAttribute("aria-current"), "page");
    await page.goBack();
    await page.waitForFunction(() => document.querySelector(".sections [aria-current=page]")?.textContent === "AI & activity");
  });

  it("lets an engineer edit and test a draft without changing the proposal", async () => {
    await reset(seeded);
    await openGolden("rita", "rita-pass");
    await page.getByRole("button", { name: "Open the code" }).click();
    const editor = page.getByRole("textbox", { name: /orders_stage\.sql, editable draft/ });
    await editor.waitFor();
    await page.locator(".cm-changedLine", { hasText: "src.net_amount_minor as net_cents" }).waitFor();
    await page.getByText("Tracer's proposal, not applied").waitFor();
    await page.getByRole("button", { name: "Test on made-up rows" }).click();
    await page.getByText("Same output as before the failure").waitFor();
    await editor.press("Control+End");
    await editor.pressSequentially("\nlimit limit");
    await page.getByText("Your draft", { exact: true }).waitFor();
    await page.getByText("You have edited the draft since this test. Test it again.").waitFor();
    await openSection("Records");
    await openSection("Code");
    await page.getByText("limit limit").waitFor();
    const saved = page.waitForEvent("download");
    await page.getByRole("button", { name: "Save patch" }).click();
    const patch = readFileSync(await (await saved).path(), "utf8");
    assert.match(patch, /^--- a\/models\/orders_stage\.sql\n\+\+\+ b\/models\/orders_stage\.sql\n@@ -13,9 \+13,10 @@/);
    assert.match(patch, /\+limit limit\n/);
    await checkContrast();
    await shot("code");
    await page.getByRole("button", { name: "Reset" }).click();
    await page.getByText("Tracer's proposal, not applied").waitFor();
    assert.equal(await page.getByText("limit limit").count(), 0);
    await page.getByRole("button", { name: "As it failed" }).click();
    await page.getByText("Failed here: Unrecognized name: net_cents at [16:12]").waitFor();
    assert.equal(await page.getByRole("textbox", { name: /as it failed, read only/ }).getAttribute("aria-readonly"), "true");
    await page.getByRole("button", { name: /Data contract ct-orders-214/ }).click();
    await page.getByRole("textbox", { name: "Data contract, read only" }).waitFor();
    await page.getByRole("button", { name: "Approve recommendation" }).waitFor();
  });

  it("replies to a question with the records behind it", async () => {
    await reset(seeded);
    await openGolden("rita", "rita-pass");
    const ask = page.getByRole("region", { name: "Ask about this incident" });
    await ask.getByRole("button", { name: "What changed before the failure?" }).click();
    await ask.getByText("The code was changed 20 minutes before the failure.").waitFor();
    await ask.getByText("Written by the model").waitFor();
    await checkContrast();
    await shot("ask");
    await ask.getByRole("button", { name: "Evidence E20" }).click();
    await page.getByRole("dialog").getByRole("heading", { name: "Evidence E20" }).waitFor();
  });

  it("names the claims that use a record and returns focus to the citation", async () => {
    await reset(seeded);
    await openGolden("rita", "rita-pass");
    await showRecords();
    const cite = cited().first();
    const id = (await cite.innerText()).trim();
    await cite.focus();
    await page.keyboard.press("Enter");
    const drawer = page.getByRole("dialog");
    await drawer.getByRole("heading", { name: `Evidence ${id}` }).waitFor();
    for (const field of ["Source", "Event time"]) await drawer.getByText(field, { exact: true }).waitFor();
    await drawer.getByText("Observed", { exact: true }).waitFor();
    await drawer.getByRole("heading", { name: "Used by" }).waitFor();
    await drawer.getByRole("button", { name: /^Evidence C\d/ }).first().click();
    await drawer.getByRole("heading", { name: /^Claim C\d/ }).waitFor();
    await page.keyboard.press("Escape");
    await drawer.waitFor({ state: "hidden" });
    assert.equal(await cite.evaluate((node) => node === document.activeElement), true, "focus returns to the citation");
  });

  it("shows what the rules would choose beside what the model chose", async () => {
    await reset({ ...seeded, modelled: true });
    await page.goto(`${BASE}/#/incidents/${GOLDEN.identity.incident_id}/usage`);
    await signIn("rita", "rita-pass");
    const asked = page.locator("article.asked");
    await asked.first().waitFor();
    for (const label of ["Rules would choose", "Model chose", "Record returned", "What changed"]) await asked.first().getByText(label, { exact: true }).waitFor();
    await asked.last().getByText("Fell back because", { exact: true }).waitFor();
    await asked.last().getByText("Rejected output", { exact: true }).waitFor();
    await checkContrast();
    await shot("model-attempts");
  });

  it("challenges the fix from the keyboard and leaves the official decision alone", async () => {
    await reset(seeded);
    await openGolden("rita", "rita-pass");
    await page.getByRole("region", { name: "Ask about this incident" }).waitFor();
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

  it("closes the decision dialog without recording anything and returns focus", async () => {
    await reset(seeded);
    await openGolden("rita", "rita-pass");
    const reject = page.getByRole("button", { name: "Reject", exact: true });
    await reject.focus();
    await page.keyboard.press("Enter");
    await page.getByRole("dialog").getByRole("textbox").waitFor();
    await page.keyboard.press("Escape");
    await page.getByRole("dialog").waitFor({ state: "hidden" });
    assert.equal(await reject.evaluate((node) => node === document.activeElement), true);
    assert.equal((await state()).writes, 0);
  });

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

  it("guides a first visit from a recorded case to a decision", async () => {
    await reset(seeded);
    await page.goto(BASE);
    await signIn("rita", "rita-pass");
    const guide = page.getByRole("region", { name: "Get started" });
    await guide.getByRole("heading", { name: "Record your decision" }).waitFor();
    await checkContrast();
    await shot("first-visit");
    await page.getByRole("link", { name: "Run a recorded case" }).click();
    await page.getByRole("heading", { name: "Recorded cases" }).waitFor();
    await page.getByLabel("Search cases").fill("quota");
    await page.getByText("Warehouse quota reached").waitFor();
    assert.equal(await page.getByText("Renamed field, documented").count(), 0);
    await page.getByLabel("Search cases").fill("");
    await checkContrast();
    await shot("recorded-cases");
    await page.getByRole("button", { name: "Investigate Renamed field, documented" }).click();
    await page.getByRole("heading", { name: "Investigating" }).waitFor();
    await page.goto(`${BASE}/#/incidents/${GOLDEN.identity.incident_id}`);
    await showRecords();
    await cited().first().click();
    await page.keyboard.press("Escape");
    await page.getByRole("link", { name: "Incidents" }).first().click();
    await guide.getByText("Check the evidence (done)").waitFor();
    await guide.getByRole("button", { name: "Hide getting started" }).click();
    assert.equal(await guide.count(), 0);
    await page.reload();
    await page.getByRole("heading", { name: "No incidents yet" }).waitFor();
    assert.equal(await guide.count(), 0, "it stays hidden");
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
    await page.getByText("What is known, what is uncertain").click();
    await page.getByText(/statements confirmed by the records/).click();
    await page.getByRole("heading", { name: "Evidence that is missing" }).waitFor();
    await openSection("Impact");
    await page.getByRole("heading", { name: "How the failure travelled" }).waitFor();
    for (const factor of golden.observation.severity.factors) await page.getByText(factor.finding.replace(/T(\d\d:\d\d):\d\dZ/g, " $1 UTC")).first().waitFor();
    for (const passed of golden.investigation.dependencies.propagation) await page.getByText(passed.component).first().waitFor();
    await checkContrast();
    await shot("propagation");
    await openSection("AI & activity");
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

  it("signs in through the identity provider and hides the password forms", async () => {
    await reset({ ...seeded, sso: "sso", ssoRefused: "unknown" });
    await page.goto(BASE);
    const link = page.getByRole("link", { name: "Continue with Example SSO" });
    await link.waitFor();
    assert.equal(await page.getByLabel("Password").count(), 0);
    await checkContrast();
    await link.click();
    await page.getByText("it has no Tracer account").waitFor();
    await checkContrast();
    await shot("login-sso-unknown");
    await reset({ ...seeded, sso: "sso" });
    await page.goto(BASE);
    await link.click();
    await page.getByRole("link", { name: "Settings", exact: true }).click();
    await page.getByText("identity provider manages this account").waitFor();
    assert.equal(await page.getByRole("heading", { name: "Change your password" }).count(), 0);
    await checkContrast();
    await shot("account-sso");
  });

  it("offers both ways to sign in when a local account stays available", async () => {
    await reset({ ...seeded, sso: "both" });
    await page.goto(BASE);
    await page.getByRole("link", { name: "Continue with Example SSO" }).waitFor();
    await checkContrast();
    await shot("login-both");
    await signIn("rita", "rita-pass");
    await page.getByRole("button", { name: "Account menu for rita" }).waitFor();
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
    await page.getByRole("button", { name: "Account menu for rita" }).waitFor();
    await page.getByRole("link", { name: "Settings", exact: true }).click();
    await page.getByRole("heading", { name: "Change your password" }).waitFor();
    await fetch(`${BASE}/__expire`, { method: "POST" });
    await page.getByRole("link", { name: "Incidents" }).click();
    await page.getByText("You were signed out after a period without activity.").waitFor();
    await signIn("rita", "rita-pass");
    await page.getByRole("button", { name: "Account menu for rita" }).waitFor();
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

it("moves between incidents from the sidebar, which can be hidden", async () => {
  await reset({ inbox: true, completed: true });
  await page.goto(BASE);
  await signIn("rita", "rita-pass");
  const recent = page.getByRole("navigation", { name: "Recent incidents" });
  await recent.getByRole("link", { name: "Recent incident" }).click();
  await page.waitForFunction(() => location.hash === "#/incidents/INC-newer");
  assert.equal(await recent.locator("[aria-current=page]").textContent(), "Recent incident");
  await checkContrast();
  await page.getByRole("button", { name: "Hide the sidebar" }).click();
  await recent.waitFor({ state: "hidden" });
  await page.reload();
  const strip = (await page.locator(".rail").boundingBox())!;
  assert.ok(strip.width > 40 && strip.width < 80, "a strip of icons stays");
  await page.getByRole("link", { name: "Incidents", exact: true }).click();
  await page.getByRole("heading", { name: "Incidents", exact: true }).waitFor();
  await checkContrast();
  await shot("sidebar-folded");
  await page.getByRole("button", { name: "Show the sidebar" }).click();
  await recent.waitFor();
});

it("finds a page or an incident from the keyboard", async () => {
  await reset({ inbox: true, completed: true });
  await page.goto(BASE);
  await signIn("rita", "rita-pass");
  await page.getByRole("heading", { name: "Incidents", exact: true }).waitFor();
  await page.keyboard.press("Control+k");
  const search = page.getByRole("combobox");
  await search.fill("recorded");
  await page.getByRole("option", { name: /Recorded cases/ }).waitFor();
  await checkContrast();
  await shot("palette");
  await page.keyboard.press("Enter");
  await page.getByRole("heading", { name: "Recorded cases" }).waitFor();
  await page.keyboard.press("Control+1");
  await page.getByRole("heading", { name: "Incidents", exact: true }).waitFor();
});

it("loads older incidents from the inbox cursor without replacing the first page", async () => {
  await reset({ inbox: true, completed: true });
  await page.goto(BASE);
  await signIn("rita", "rita-pass");
  await page.locator("#main").getByText("Recent incident", { exact: true }).waitFor();
  await page.getByRole("button", { name: "Load more" }).click();
  await page.getByText("Older critical incident", { exact: true }).waitFor();
  assert.equal(await page.locator("#main").getByText("Recent incident", { exact: true }).count(), 1);
  assert.equal(await page.getByRole("button", { name: "Load more" }).count(), 0);
});
