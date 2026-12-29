import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";

const ALLOWED = new Set(["MIT", "ISC", "0BSD", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "CC0-1.0", "Unlicense", "BlueOak-1.0.0", "OFL-1.1"]);
const lines = execFileSync("npm", ["ls", "--omit=dev", "--all", "--parseable"], { encoding: "utf8" }).trim().split("\n").slice(1);
const bad = [];
for (const dir of new Set(lines)) {
  const pkg = JSON.parse(readFileSync(join(dir, "package.json"), "utf8"));
  const licence = typeof pkg.license === "string" ? pkg.license : pkg.license?.type ?? "";
  const terms = licence.replace(/[()]/g, "").split(/\s+OR\s+/);
  if (!terms.some((term) => ALLOWED.has(term.trim()))) bad.push(`${pkg.name}@${pkg.version}: ${licence || "none"}`);
}
if (bad.length) {
  console.error(`Production dependencies without a permissive licence:\n${bad.join("\n")}`);
  process.exit(1);
}
console.log(`${new Set(lines).size} production packages, all permissive`);
