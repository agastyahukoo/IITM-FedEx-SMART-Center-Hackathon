import { createHash } from "node:crypto";
import { readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../dist-html/", import.meta.url));
let page = readFileSync(join(root, "index.html"), "utf8");
const files = readdirSync(join(root, "assets"));
const read = (ending) => files.filter((f) => f.endsWith(ending)).map((f) => readFileSync(join(root, "assets", f), "utf8")).join("\n");
const script = read(".js").replaceAll("</script", "<\\/script").replaceAll("<!--", "<\\!--");
const style = read(".css").replaceAll("</style", "<\\/style");
const hash = createHash("sha256").update(script).digest("base64");
const policy = `default-src 'none'; script-src 'sha256-${hash}'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'`;
page = page
  .replace(/\s*<script[^>]*><\/script>/g, "")
  .replace(/\s*<link[^>]*rel="stylesheet"[^>]*>/g, "")
  .replace("<head>", () => `<head>\n    <meta http-equiv="Content-Security-Policy" content="${policy}" />`)
  .replace("</head>", () => `<style>${style}</style></head>`)
  .replace("</body>", () => `<script type="module">${script}</script></body>`);
if (/(?:src|href)="\/assets/.test(page)) throw new Error("the page still points to a separate file");
rmSync(join(root, "assets"), { recursive: true });
rmSync(join(root, "index.html"));
writeFileSync(join(root, "Tracer-Review-replay.html"), page);
console.log(`dist-html/Tracer-Review-replay.html, ${(page.length / 1e6).toFixed(1)} MB, one file`);
