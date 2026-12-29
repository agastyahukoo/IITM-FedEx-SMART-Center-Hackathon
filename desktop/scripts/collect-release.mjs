import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { copyFileSync, existsSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { basename, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("..", import.meta.url));
const release = join(root, "release");
const { version } = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
const config = JSON.parse(readFileSync(join(root, "src-tauri/tauri.conf.json"), "utf8"));
const library = JSON.parse(readFileSync(join(root, "cases/index.json"), "utf8"));
if (config.version !== version) throw new Error("the viewer has two different versions");
const git = (...args) => execFileSync("git", args, { cwd: root, encoding: "utf8" }).trim();

const built = join(root, "installers");
const installers = existsSync(built) ? readdirSync(built).filter((f) => f.endsWith("-setup.exe")) : [];
if (installers.some((f) => !f.includes(`-${version}-`))) throw new Error("an installer has another version; build again");
const page = join(root, "dist-html/Tracer-Review-replay.html");
if (!existsSync(page)) throw new Error("run npm run build:html --prefix desktop first");

rmSync(release, { recursive: true, force: true });
mkdirSync(release);
const files = [];
const add = (from, name = basename(from)) => {
  copyFileSync(from, join(release, name));
  files.push(name);
};
for (const name of installers) add(join(built, name));
add(page);

function signature(name) {
  if (process.platform !== "win32") return "not checked: signatures can only be read on Windows";
  const command = "(Get-AuthenticodeSignature -LiteralPath $env:INSTALLER).Status.ToString()";
  return execFileSync("powershell", ["-NoProfile", "-Command", command], {
    encoding: "utf8",
    env: { ...process.env, INSTALLER: join(release, name) },
  }).trim();
}

const signed = installers.map((name) => {
  const status = signature(name);
  return `Installer: ${name}, ${status === "NotSigned" ? "unsigned" : `signature ${status}`}`;
});
const facts = [
  `Version: ${version}`,
  `Source revision: ${git("rev-parse", "HEAD")}${git("status", "--porcelain") ? " with uncommitted changes" : ""}`,
  `Cases recorded at: ${library.source_commit}`,
  ...(installers.length ? [`Built for: ${readFileSync(join(built, "target.txt"), "utf8").trim()} on ${process.platform}`] : []),
  ...(signed.length ? signed : ["Installer: not built"]),
];
writeFileSync(join(release, "BUILD.txt"), `${facts.join("\n")}\n`);
add(join(root, "JUDGES.md"));
files.push("BUILD.txt");
const sums = files.sort().map((f) => `${createHash("sha256").update(readFileSync(join(release, f))).digest("hex")}  ${f}`);
writeFileSync(join(release, "SHA256SUMS.txt"), `${sums.join("\n")}\n`);
console.log(`${release}\n${facts.join("\n")}\n${sums.join("\n")}`);
