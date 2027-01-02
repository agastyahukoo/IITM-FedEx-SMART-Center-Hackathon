import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";

const root = fileURLToPath(new URL("../../..", import.meta.url));
const { chromium } = await import(new URL("../../../ui/node_modules/playwright/index.mjs", import.meta.url));
const { values } = parseArgs({
  options: {
    payload: { type: "string", default: join(root, "desktop/app/payload") },
    python: { type: "string" },
    postgres: { type: "string" },
    data: { type: "string" },
    shots: { type: "string" },
    channel: { type: "string" },
  },
});
const payload = resolve(values.payload);
const python = values.python ?? join(payload, "python/python.exe");
const data = values.data ? resolve(values.data) : mkdtempSync(join(tmpdir(), "tracer-app-"));
const long = (path) => (process.platform === "win32" ? `\\\\?\\${path}` : path);
const launcher = ["-X", "utf8", long(join(payload, "app/launcher.py")), "--data", long(data)];
const extra = values.postgres ? ["--postgres", values.postgres] : [];
if (values.shots) mkdirSync(values.shots, { recursive: true });

function start() {
  const began = Date.now();
  const child = spawn(long(python), [...launcher, ...extra], { stdio: ["pipe", "pipe", "inherit"] });
  const heard = [];
  const waiting = [];
  createInterface({ input: child.stdout }).on("line", (line) => {
    const event = JSON.parse(line);
    console.log(`${((Date.now() - began) / 1000).toFixed(1)} s`, event.event, event.text ?? "");
    heard.push(event);
    waiting.splice(0).forEach((again) => again());
  });
  const ended = new Promise((done) => child.on("exit", (code) => done(code)));
  void ended.then(() => waiting.splice(0).forEach((again) => again()));
  const next = async (...names) => {
    for (;;) {
      const at = heard.findIndex((e) => names.includes(e.event));
      if (at >= 0) return heard.splice(at, 1)[0];
      if (child.exitCode !== null) throw new Error(`the launcher ended with ${child.exitCode} before ${names}: ${JSON.stringify(heard)}`);
      await new Promise((again) => waiting.push(again));
    }
  };
  return { next, ended, say: (words) => child.stdin.write(`${words}\n`), close: () => child.stdin.end() };
}

async function ready(app) {
  const event = await app.next("ready", "failed");
  assert.equal(event.event, "ready", JSON.stringify(event));
  return event.url;
}

const ADMIN = "correct horse 9";
const REVIEWER = "review it well 1";
const prepared = spawnSync(long(python), [...launcher, ...extra, "--rehearse"], { encoding: "utf8" });
assert.equal(prepared.status, 0, prepared.stdout + prepared.stderr);
let app = start();
let browser;
let page;
try {
  let url = await ready(app);
  browser = await chromium.launch({ channel: values.channel });
  page = await browser.newPage({ viewport: { width: 1440, height: 860 }, deviceScaleFactor: values.shots ? 2 : 1, reducedMotion: "reduce" });
  page.setDefaultTimeout(30000);
  // The page as it looks inside Tracer's own window. What it asks of the window goes nowhere here.
  await page.addInitScript(() => {
    Object.defineProperty(window, "tracerWindow", { value: true });
    window.open = () => null;
  });
  const errors = [];
  page.on("pageerror", (error) => errors.push(String(error)));
  const shot = (name) => values.shots && page.screenshot({ path: join(values.shots, `${name}.png`) });
  const signIn = async (user, password) => {
    await page.getByLabel("Username").fill(user);
    await page.getByLabel("Password").fill(password);
    await page.getByRole("button", { name: "Sign in" }).click();
  };

  await page.goto(new URL("/", url).href);
  await page.getByRole("heading", { name: "Welcome to Tracer" }).waitFor();
  await shot("0-welcome");
  await page.getByRole("button", { name: "Get started" }).click();
  await page.getByText("Open Tracer from its own window").waitFor();
  await page.goto(url);
  await page.reload();
  await page.getByRole("heading", { name: "Create your account" }).waitFor();
  await shot("1-account");
  await page.getByLabel("Password", { exact: true }).fill(ADMIN);
  await page.getByLabel("Repeat the password").fill(ADMIN);
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByRole("heading", { name: "Choose your AI" }).waitFor();
  await page.getByRole("button", { name: /On this computer/ }).waitFor({ timeout: 90000 });
  await shot("2-ai");
  await page.getByRole("button", { name: /Rules only/ }).click();
  await page.getByLabel("Reviewer username").fill("rita");
  await page.getByLabel("Password", { exact: true }).fill(REVIEWER);
  await page.getByLabel("Repeat the password").fill(REVIEWER);
  await page.getByRole("button", { name: "Create reviewer" }).click();
  await page.getByText("Setup is complete").waitFor();
  await page.getByRole("button", { name: "Run the sample incident" }).click();
  await page.getByRole("heading", { name: "Why it failed" }).waitFor({ timeout: 90000 });
  await page.getByRole("navigation", { name: "Recent incidents" }).getByText("zephyr_stage_orders").waitFor();
  await shot("3-sample");
  console.log("sample investigated");

  await page.getByRole("link", { name: "Models", exact: true }).click();
  await page.getByRole("button", { name: /^Get / }).first().waitFor();
  await page.getByRole("button", { name: /^Claude/ }).waitFor();
  assert.equal(await page.getByRole("alert").count(), 0);
  if (existsSync(join(payload, "ollama"))) {
    await page.waitForFunction(async () => (await (await fetch("/api/v1/models/status")).json()).ollama_state === "running", null, { polling: 1000 });
    console.log("the Ollama that comes with the app runs");
  }
  await shot("3b-models");
  await page.getByRole("button", { name: /^Claude/ }).click();
  await page.getByRole("dialog").getByRole("textbox", { name: "API key" }).waitFor();
  await shot("3c-service");
  await page.keyboard.press("Escape");
  await page.getByRole("link", { name: "Settings", exact: true }).click();
  await page.getByRole("link", { name: "Network" }).click();
  const downloads = page.getByRole("switch", { name: "Allow Model downloads" });
  assert.equal(await downloads.getAttribute("aria-checked"), "true");
  await downloads.click();
  await page.getByText("Recent changes").click();
  await page.getByText(/Model downloads: stopped by admin/).waitFor();
  await downloads.click();
  await page.getByText(/Model downloads: allowed by admin/).waitFor();
  await shot("3d-network");
  console.log("models and connections shown");

  await page.getByRole("button", { name: "Account menu for admin" }).click();
  await page.getByRole("menuitem", { name: "Sign out" }).click();
  await signIn("rita", REVIEWER);
  await page.getByRole("heading", { name: "Incidents" }).waitFor();
  await page.locator(".queue li").first().waitFor();
  const before = await page.locator(".queue li").count();
  app.say("break");
  assert.match((await app.next("notice", "problem")).text, /Tracer should notice/);
  await page.waitForFunction((count) => document.querySelectorAll(".queue li").length > count, before, { timeout: 90000 });
  await shot("4-live");
  console.log("live failure noticed");
  app.say("repair");
  assert.match((await app.next("notice", "problem")).text, /normally again/);

  app.say(`import ${join(payload, "app/samples/memory_limit_lowered")}`);
  assert.match((await app.next("notice", "problem")).text, /was added/);
  await page.getByRole("link", { name: "Recorded cases" }).click();
  await page.getByText(/memory limit lowered \d+/i).first().waitFor({ timeout: 60000 });
  console.log("own folder added");
  await page.locator("li", { hasText: /renamed field with an agreed/i }).getByRole("button").first().click();
  await page.getByRole("heading", { name: "Why it failed" }).waitFor({ timeout: 90000 });
  await page.getByRole("button", { name: "Open the code" }).click();
  await page.getByRole("button", { name: "Test on made-up rows" }).click();
  await page.getByText("Same output as before the failure").waitFor({ timeout: 60000 });
  await shot("5-code");
  const [patch] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Save patch" }).click()]);
  assert.match(patch.suggestedFilename(), /\.patch$/);
  await page.getByRole("button", { name: "Approve recommendation" }).click();
  await page.getByRole("button", { name: "Confirm decision" }).click();
  await page.getByText("No change applied").waitFor();
  await shot("6-approved");
  console.log("draft tested and decision recorded");
  assert.deepEqual(errors, []);
  assert.ok(existsSync(join(data, "keys.json")));

  app.close();
  assert.equal(await app.ended, 0);
  assert.ok(!existsSync(join(data, "database/postmaster.pid")), "the database is still running");
  app = start();
  url = await ready(app);
  assert.doesNotMatch(url, /start/);
  await page.goto(url);
  await page.locator(".queue li").nth(before).waitFor();
  console.log("everything kept after a restart");
  app.close();
  assert.equal(await app.ended, 0);
} catch (error) {
  if (page && values.shots) await page.screenshot({ path: join(values.shots, "failure.png") }).catch(() => undefined);
  const logs = join(data, "logs");
  for (const name of existsSync(logs) ? readdirSync(logs) : []) console.error(`== ${name}\n${readFileSync(join(logs, name), "utf8").slice(-2500)}`);
  app.close();
  throw error;
} finally {
  await browser?.close();
}
if (!values.data) rmSync(data, { recursive: true, force: true, maxRetries: 5, retryDelay: 1000 });
console.log("passed");
