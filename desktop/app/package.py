import hashlib
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RELEASE = HERE / "release"
CROSS = "x86_64-pc-windows-gnu"


def text_of(*words: str) -> str:
    return subprocess.run(words, cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def main() -> None:
    if not (HERE / "payload/python/python.exe").is_file():
        raise SystemExit("Run desktop/app/build.py first.")
    npm = shutil.which("npm") or sys.exit("Install Node.js 22 with npm.")
    if not (ROOT / "desktop/node_modules/@tauri-apps/cli").is_dir():
        subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=ROOT / "desktop", check=True)
    cross = [] if sys.platform == "win32" else ["--target", CROSS]
    tauri = ROOT / "desktop/node_modules/@tauri-apps/cli/tauri.js"
    subprocess.run(
        ["node", str(tauri), "build", "--ci", "--bundles", "nsis", *cross, "--", "--locked"],
        cwd=HERE / "src-tauri",
        check=True,
    )
    target = Path(os.environ.get("CARGO_TARGET_DIR", HERE / "src-tauri/target"))
    folder = target / (CROSS if cross else "") / "release/bundle/nsis"
    installer = max(folder.glob("Tracer_*_x64-setup.exe"), key=lambda p: p.stat().st_mtime)
    with installer.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    commit = text_of("git", "rev-parse", "HEAD")
    changed = (
        " with uncommitted changes" if text_of("git", "status", "--porcelain", "--untracked-files=no") else ""
    )
    notes = (HERE / "INSTALL.txt").read_text(encoding="utf-8")
    notes += f"\nBuilt from commit {commit}{changed}\nSHA-256 of {installer.name}:\n{digest}\n"
    shutil.rmtree(RELEASE, ignore_errors=True)
    RELEASE.mkdir()
    with zipfile.ZipFile(RELEASE / "Tracer-1.2.0-windows.zip", "w", zipfile.ZIP_STORED) as archive:
        archive.write(installer, installer.name)
        archive.writestr("README.txt", notes.replace("\n", "\r\n"))
        archive.write(HERE / "payload/THIRD-PARTY.txt", "THIRD-PARTY.txt")
    for path in RELEASE.iterdir():
        print(f"{path} {path.stat().st_size / 1e6:.0f} MB")


if __name__ == "__main__":
    main()
