import { execFileSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const LIMIT = 4;
const root = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const source = resolve(root, process.argv[2] ?? "docs/DESIGN.md");
const output = resolve(root, "runs/design.pdf");
const style = `<style>
body { font: 10.5pt/1.4 "DejaVu Sans", Arial, sans-serif; max-width: none; margin: 0; padding: 0; }
h1 { font-size: 16pt; margin: 0 0 6pt; } h2 { font-size: 12.5pt; margin: 12pt 0 4pt; }
p, li { margin: 3pt 0; } pre { font-size: 8.5pt; line-height: 1.25; }
code { font-size: 9pt; } header, nav, figcaption { display: none; }
figure { margin: 6pt 0; } img { width: 100%; }
table { break-inside: avoid; border-collapse: collapse; width: 100%; margin: 6pt 0; font-size: 9.5pt; }
td:first-child { white-space: nowrap; }
td, th { border-bottom: 0.5pt solid #bbb; padding: 2.5pt 6pt 2.5pt 0; text-align: left; vertical-align: top; }
</style>`;
const html = execFileSync("pandoc", [source, "--from", "gfm", "--to", "html5", "--standalone", "--embed-resources", "--resource-path", dirname(source), "--metadata", "title=Design"])
  .toString()
  .replace("</head>", `${style}</head>`);
const browser = await chromium.launch(process.env.CHROMIUM ? { executablePath: process.env.CHROMIUM } : {});
const page = await browser.newPage();
await page.setContent(html);
const pdf = await page.pdf({ format: "A4", margin: { top: "18mm", bottom: "18mm", left: "18mm", right: "18mm" } });
await browser.close();
mkdirSync(dirname(output), { recursive: true });
writeFileSync(output, pdf);
const pages = (pdf.toString("latin1").match(/\/Type\s*\/Page(?![s\w])/g) ?? []).length;
console.log(`${source}: ${pages} A4 pages (limit ${LIMIT}); wrote ${output}`);
process.exit(pages > 0 && pages <= LIMIT ? 0 : 1);
