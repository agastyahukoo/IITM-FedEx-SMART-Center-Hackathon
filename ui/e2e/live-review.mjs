import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { chromium } from "playwright";

const base = process.env.BASE;
const cases = JSON.parse(process.env.CASES);
const out = process.env.OUT;
mkdirSync(out, { recursive: true });
const log = [];
const step = (text) => {
  log.push(text);
  console.log(text);
};

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
await page.goto(base + "/");
await page.getByLabel("Username").fill(process.env.REVIEWER);
await page.getByLabel("Password").fill(process.env.PASSWORD);
await page.getByRole("button", { name: "Sign in" }).click();
await page.getByRole("link", { name: "Incidents", exact: true }).waitFor();
step("signed in through the login form");

process.on("uncaughtException", async (error) => {
  await page.screenshot({ path: join(out, "failure.png"), fullPage: true }).catch(() => {});
  writeFileSync(join(out, "failure.html"), await page.content().catch(() => ""));
  console.error(error);
  process.exit(1);
});
for (const [index, item] of cases.entries()) {
  await page.goto(`${base}/#/incidents/${item.incident}`);
  await page.getByRole("heading", { name: "Why it failed" }).waitFor();
  const root = (await page.locator(".summary .why p.lead").first().evaluate((node) => {
    const copy = node.cloneNode(true);
    copy.querySelectorAll(".refs").forEach((refs) => refs.remove());
    return copy.textContent;
  })).trim();
  assert.equal(root, item.root, "root cause shown in the UI matches package.json");
  await page.getByText(item.first, { exact: true }).first().waitFor();
  step(`${item.label}: UI shows the package root cause and first failing component`);
  const evidence = page.getByRole("button", { name: /^Evidence E\d+$/ }).first();
  await evidence.waitFor();
  const id = (await evidence.textContent()).trim().replace(/^Evidence\s*/, "") || (await evidence.getAttribute("aria-label")).replace("Evidence ", "");
  await evidence.click();
  await page.getByRole("dialog").getByRole("heading", { name: new RegExp(id + "$") }).waitFor();
  await page.getByRole("dialog").getByText("Sanitized record").waitFor();
  step(`${item.label}: evidence link ${id} opened its sanitized record`);
  await page.keyboard.press("Escape");
  if (index === 0) {
    const more = page.getByRole("button", { name: "Request more evidence" });
    await more.focus();
    await page.keyboard.press("Enter");
    await page.getByRole("dialog").getByText("This revision stays as it is").waitFor();
    await page.keyboard.press("Escape");
    await page.getByRole("dialog").waitFor({ state: "detached" });
    step(`${item.label}: decision dialog opens with Enter and closes with Escape`);
  }
  const label = { approve: /^Approve/, reject: /^Reject$/, request_more: /^Request more evidence$/ }[item.decision];
  await page.getByRole("button", { name: label }).click();
  if (item.note) await page.getByRole("dialog").locator("textarea").fill(item.note);
  await page.getByRole("button", { name: "Confirm decision" }).click();
  await page.waitForFunction(
    (more) => document.body.innerText.includes("No change applied.") || (more && document.body.innerText.includes("· Revision 2")),
    item.decision === "request_more",
  );
  step(`${item.label}: ${item.decision} recorded through the UI`);
  if (item.decision === "request_more") {
    await page.reload();
    await page.getByText(`Follow-up of revision 1: ${item.note}`).waitFor({ timeout: 120000 });
    step(`${item.label}: revision 2 shows the follow-up question it answers`);
  }
  await page.screenshot({ path: join(out, `${item.label}-wide.png`), fullPage: true });
}

await page.setViewportSize({ width: 390, height: 844 });
await page.goto(`${base}/#/incidents/${cases[0].incident}`);
await page.getByRole("heading", { name: "Why it failed" }).waitFor();
const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
assert.ok(overflow <= 1, `no horizontal overflow on a narrow screen (overflow ${overflow}px)`);
await page.screenshot({ path: join(out, `narrow.png`), fullPage: true });
step("narrow screen: no horizontal overflow");
await browser.close();
writeFileSync(join(out, "browser.json"), JSON.stringify({ steps: log }, null, 1));
