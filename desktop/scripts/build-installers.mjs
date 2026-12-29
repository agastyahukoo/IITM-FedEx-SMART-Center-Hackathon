import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("..", import.meta.url));
const target = process.argv[2] ?? "x86_64-pc-windows-msvc";
const { version } = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
const output = join(process.env.CARGO_TARGET_DIR ?? join(root, "src-tauri/target"), target, "release/bundle/nsis");
const installers = join(root, "installers");
const runtime = { bundle: { windows: { webviewInstallMode: { type: "offlineInstaller", silent: true } } } };
const kinds = [
  [`Tracer-Review-${version}-x64-setup.exe`, []],
  [`Tracer-Review-${version}-x64-offline-setup.exe`, ["--config", JSON.stringify(runtime)]],
];

rmSync(installers, { recursive: true, force: true });
mkdirSync(installers);
for (const [name, extra] of kinds) {
  rmSync(output, { recursive: true, force: true });
  const cli = join(root, "node_modules/@tauri-apps/cli/tauri.js");
  execFileSync(process.execPath, [cli, "build", "--target", target, "--bundles", "nsis", ...extra, "--", "--locked"], { cwd: root, stdio: "inherit" });
  const built = readdirSync(output).filter((f) => f.endsWith("-setup.exe") && f.includes(`_${version}_`));
  if (built.length !== 1) throw new Error(`expected one installer in ${output}, found ${built.length}`);
  renameSync(join(output, built[0]), join(installers, name));
}
writeFileSync(join(installers, "target.txt"), `${target}\n`);
console.log(readdirSync(installers).join("\n"));
