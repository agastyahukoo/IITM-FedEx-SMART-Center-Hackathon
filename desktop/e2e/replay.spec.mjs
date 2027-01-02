import assert from "node:assert/strict";
import { createServer } from "node:http";
import { existsSync, mkdirSync, readFileSync } from "node:fs";
import { extname, join } from "node:path";
import { after, before, describe, it } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { chromium } from "playwright";

const root = fileURLToPath(new URL("..", import.meta.url));
const { app } = JSON.parse(readFileSync(join(root, "src-tauri/tauri.conf.json"), "utf8"));
const policy = Object.entries(app.security.csp).map(([name, value]) => `${name} ${value}`).join("; ");
const { cases } = JSON.parse(readFileSync(join(root, "cases/index.json"), "utf8"));
const TYPES = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2" };
const TABS = [["Overview"], ["Change", "Code"], ["Change", "Risks & checks"], ["Investigation", "Records"], ["Investigation", "Timeline"], ["Investigation", "Explanations"], ["Investigation", "Impact"], ["AI & activity"]];
const shots = process.env.SHOTS;

let server, browser, origin;

before(async () => {
  server = createServer((request, response) => {
    const path = new URL(request.url, "http://localhost").pathname;
    const file = join(root, "dist", path === "/" ? "index.html" : path);
    if (path.includes("..") || !existsSync(file)) return response.writeHead(404).end();
    response.writeHead(200, { "Content-Type": TYPES[extname(file)] ?? "application/octet-stream", "Content-Security-Policy": policy });
    response.end(readFileSync(file));
  });
  await new Promise((done) => server.listen(0, "127.0.0.1", done));
  origin = `http://127.0.0.1:${server.address().port}`;
  browser = await chromium.launch();
  if (shots) mkdirSync(shots, { recursive: true });
});

after(async () => {
  await browser?.close();
  await new Promise((done) => server.close(done));
});

async function opened(address, allowed) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 820 } });
  await context.addInitScript(() => Object.freeze(Object.prototype));
  context.setDefaultTimeout(5000);
  const page = await context.newPage();
  const outside = [];
  const errors = [];
  page.on("request", (request) => allowed(request.url()) || outside.push(`${request.method()} ${request.url()}`));
  page.on("pageerror", (error) => errors.push(String(error)));
  page.on("console", (message) => message.type() === "error" && errors.push(message.text()));
  context.on("page", (other) => other !== page && outside.push(`window ${other.url()}`));
  await page.goto(address);
  await page.getByText("Offline replay", { exact: true }).last().waitFor();
  return { context, page, outside, errors };
}

const surfaces = [
  ["the installed window", () => [`${origin}/`, (url) => url.startsWith(`${origin}/`) && !url.includes("/api/")]],
  [
    "the single HTML file",
    () => {
      const file = pathToFileURL(join(root, "dist-html/Tracer-Review-replay.html")).href;
      return [file, (url) => url === file || url.startsWith("data:")];
    },
  ],
];

for (const [name, of] of surfaces)
  describe(name, () => {
    it("shows every case and tab without a request, an error or a decision control", async () => {
      const { context, page, outside, errors } = await opened(...of());
      await page.getByRole("heading", { name: "Incidents" }).waitFor();
      assert.equal(await page.getByRole("button", { name: /Browse bundles|Report/ }).count(), 0);
      assert.equal(await page.getByRole("button", { name: "Sign out" }).isVisible(), false);
      assert.deepEqual((await page.locator(".queue .tag").allInnerTexts()).slice(0, 2), ["Proposed", "Withheld"]);
      assert.equal(await page.getByText("Awaiting review").count(), 0);
      if (shots) await page.screenshot({ path: join(shots, "queue.png") });
      for (const entry of cases) {
        await page.getByRole("button", { name: new RegExp(entry.title) }).click();
        await page.getByText("Read only. A reviewer must record the decision.").waitFor();
        assert.equal(await page.getByText("Offline replay", { exact: true }).last().isVisible(), true);
        assert.equal(await page.getByRole("button", { name: /^(?:Approve|Accept|Reject|Request more)/ }).count(), 0);
        if (shots) await page.screenshot({ path: join(shots, `${entry.id}.png`) });
        if (entry.id === "freight-conflict") {
          await page.locator(".against").getByRole("button", { name: "E26" }).waitFor();
          await page.locator(".against").getByRole("button", { name: "E27" }).waitFor();
        }
        for (const [group, view] of TABS) {
          const tab = view ?? group;
          await page.getByRole("navigation", { name: "Investigation sections" }).getByRole("link", { name: group, exact: true }).click();
          if (view) await page.getByRole("navigation", { name: `${group} views` }).getByRole("link", { name: view, exact: true }).click();
          await page.locator(".detail").waitFor();
          if (tab === "Code") {
            assert.equal(await page.getByRole("button", { name: "Test on made-up rows" }).count(), 0);
            if (entry.id === "verified-rename") {
              const saved = page.waitForEvent("download");
              await page.getByRole("button", { name: "Save patch" }).click();
              assert.match((await saved).suggestedFilename(), /orders_stage.*\.patch$/);
            }
          }
          if (tab === "AI & activity") await page.getByText(/ of \d+ steps/).waitFor();
        }
        await page.getByRole("link", { name: "Trace", exact: true }).click();
        await page.getByRole("dialog").getByText("What fired, and is it real?").first().waitFor();
        await page.getByRole("button", { name: "Close file" }).click();
        await page.getByRole("link", { name: /Incidents/ }).last().click();
        await page.getByRole("heading", { name: "Incidents" }).waitFor();
      }
      assert.deepEqual(outside, []);
      assert.deepEqual(errors, []);
      assert.deepEqual(await page.evaluate(() => window.replayRefusals()), []);
      await context.close();
    });

    it("refuses approvals, other addresses, sockets, windows and links", async () => {
      const { context, page, outside } = await opened(...of());
      const result = await page.evaluate(async () => {
        const tried = {};
        const attempt = async (key, action) => {
          try {
            const value = await action();
            tried[key] = value instanceof Response ? value.status : value;
          } catch (error) {
            tried[key] = error.constructor.name;
          }
        };
        await attempt("approve", () => fetch("/api/v1/incidents/x/packages/1/review", { method: "POST", body: "{}" }));
        await attempt("outside", () => fetch("https://example.com/collect"));
        await attempt("local", () => fetch("http://127.0.0.1:8000/api/v1/auth/me"));
        await attempt("native", () => fetch("http://ipc.localhost/plugin%3Ashell%7Copen", { method: "POST" }));
        await attempt("socket", () => new WebSocket("wss://example.com"));
        await attempt("xhr", () => new XMLHttpRequest());
        await attempt("events", () => new EventSource("https://example.com"));
        await attempt("beacon", () => navigator.sendBeacon("https://example.com", "x"));
        await attempt("window", () => window.open("https://example.com"));
        const link = document.body.appendChild(document.createElement("a"));
        link.href = "https://example.com/";
        link.click();
        link.remove();
        return { tried, refused: window.replayRefusals().length };
      });
      assert.deepEqual(result.tried, {
        approve: 403,
        outside: "TypeError",
        local: "TypeError",
        native: "TypeError",
        socket: "TypeError",
        xhr: "TypeError",
        events: "TypeError",
        beacon: false,
        window: null,
      });
      assert.equal(result.refused, 10);
      assert.deepEqual(outside, []);
      await context.close();
    });

    it("shows recorded text as text", async () => {
      const { context, page } = await opened(...of());
      assert.equal(await page.evaluate(() => document.querySelectorAll("#root script, #root iframe, #root img, #root object").length), 0);
      assert.equal(await page.getByRole("button", { name: "Open live Tracer" }).count(), 0);
      await context.close();
    });
  });
