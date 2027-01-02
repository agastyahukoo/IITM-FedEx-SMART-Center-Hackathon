"""Build the installer for this kind of computer from the payload that build.py made."""

import hashlib
import json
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
VERSION = json.loads((HERE / "src-tauri/tauri.conf.json").read_text(encoding="utf-8"))["version"]

# How a program or library for a Mac begins
MACHO = {bytes.fromhex(word) for word in ("cffaedfe", "cafebabe")}


def text_of(*words: str) -> str:
    return subprocess.run(words, cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def bundled(kind: str, *more: str) -> Path:
    """Run Tauri, and name the folder that holds what it made."""
    npm = shutil.which("npm") or sys.exit("Install Node.js 22 with npm.")
    if not (ROOT / "desktop/node_modules/@tauri-apps/cli").is_dir():
        subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=ROOT / "desktop", check=True)
    tauri = ROOT / "desktop/node_modules/@tauri-apps/cli/tauri.js"
    subprocess.run(
        ["node", str(tauri), "build", "--ci", "--bundles", kind, *more, "--", "--locked"],
        cwd=HERE / "src-tauri",
        check=True,
    )
    target = Path(os.environ.get("CARGO_TARGET_DIR", HERE / "src-tauri/target"))
    return target / (more[1] if more else "") / "release/bundle"


def windows() -> Path:
    cross = () if sys.platform == "win32" else ("--target", CROSS)
    folder = bundled("nsis", *cross) / "nsis"
    return max(folder.glob("Tracer_*_x64-setup.exe"), key=lambda p: p.stat().st_mtime)


def macos() -> Path:
    """The app with its payload, signed, in a disk image with a link to the Applications folder."""
    made = bundled("app") / "macos/Tracer.app"
    staged = HERE / "src-tauri/target/image"
    shutil.rmtree(staged, ignore_errors=True)
    staged.mkdir(parents=True)
    app = staged / "Tracer.app"
    shutil.copytree(made, app, symlinks=True)
    shutil.copytree(HERE / "payload", app / "Contents/Resources/payload", symlinks=True)
    # "-" signs for this computer only. Give a Developer ID to sign for everybody.
    identity = os.environ.get("TRACER_SIGNING_IDENTITY", "-")
    hardened = () if identity == "-" else ("--options", "runtime", "--timestamp")
    for path in sorted((app / "Contents/Resources/payload").rglob("*")):
        if path.is_file() and not path.is_symlink() and path.open("rb").read(4) in MACHO:
            subprocess.run(["codesign", "--force", *hardened, "--sign", identity, str(path)], check=True)
    subprocess.run(["codesign", "--force", *hardened, "--sign", identity, str(app)], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)
    (staged / "Applications").symlink_to("/Applications")
    image = HERE / f"src-tauri/target/Tracer_{VERSION}_aarch64.dmg"
    image.unlink(missing_ok=True)
    words = [
        "hdiutil",
        "create",
        "-volname",
        "Tracer",
        "-srcfolder",
        str(staged),
        "-format",
        "UDZO",
        str(image),
    ]
    subprocess.run(words, check=True)
    return image


def main() -> None:
    mac = (HERE / "payload/python/bin/python3").exists()
    if not mac and not (HERE / "payload/python/python.exe").is_file():
        raise SystemExit("Run desktop/app/build.py first.")
    if mac and sys.platform != "darwin":
        raise SystemExit("The payload is for a Mac, and the app can only be put together on a Mac.")
    installer = macos() if mac else windows()
    with installer.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    commit = text_of("git", "rev-parse", "HEAD")
    changed = (
        " with uncommitted changes" if text_of("git", "status", "--porcelain", "--untracked-files=no") else ""
    )
    notes = (HERE / ("INSTALL-macOS.txt" if mac else "INSTALL.txt")).read_text(encoding="utf-8")
    notes += f"\nBuilt from commit {commit}{changed}\nSHA-256 of {installer.name}:\n{digest}\n"
    shutil.rmtree(RELEASE, ignore_errors=True)
    RELEASE.mkdir()
    name = f"Tracer-{VERSION}-{'macos' if mac else 'windows'}.zip"
    with zipfile.ZipFile(RELEASE / name, "w", zipfile.ZIP_STORED) as archive:
        archive.write(installer, installer.name)
        archive.writestr("README.txt", notes if mac else notes.replace("\n", "\r\n"))
        for name in ("LICENSE", "NOTICE", "THIRD-PARTY.txt"):
            archive.write(HERE / "payload" / name, name)
    for path in RELEASE.iterdir():
        print(f"{path} {path.stat().st_size / 1e6:.0f} MB")


if __name__ == "__main__":
    main()
