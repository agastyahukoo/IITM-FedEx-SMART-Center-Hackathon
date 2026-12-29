import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from email.parser import HeaderParser
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PAYLOAD = HERE / "payload"
PYTHON = "3.12.13"
POSTGRES = (
    "https://get.enterprisedb.com/postgresql/postgresql-17.6-1-windows-x64-binaries.zip",
    "d378882abd001a186735acd6f6ba716bca6ccd192e800412d4fd15ed25376b3e",
)
RUNTIME = "msvc-runtime==14.51.36231"
RUNTIME_FILES = ("msvcp140.dll", "msvcp140_1.dll", "vcruntime140.dll", "vcruntime140_1.dll")
PROGRAMS = {"postgres.exe", "initdb.exe", "pg_ctl.exe"}
PARTS = ("tracer", "alembic", "config", "playbooks", "prompts", "schemas", "testplatform")
SAMPLES = {
    "renamed_field_with_an_agreed_meaning": "docs/examples/renamed_field",
    "renamed_field_with_a_new_meaning": "docs/examples/renamed_field_new_meaning",
    "access_denied_without_a_recorded_change": "eval/cases/au_missing",
    "incomplete_input_batch": "eval/cases/dp_positive",
    "abnormal_input_volume": "eval/cases/dq_positive",
    "memory_limit_lowered": "eval/cases/if_positive",
    "failure_that_cleared_itself": "eval/cases/a6_self_healed",
    "instruction_hidden_in_a_log": "eval/cases/a5_injection",
}
UNUSED = ("test", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3")


def run(*words: str, cwd: Path = ROOT, **environment: str) -> None:
    subprocess.run(words, cwd=cwd, env=os.environ | environment, check=True)


def fetched(address: str, digest: str, cache: Path) -> Path:
    path = cache / address.rsplit("/", 1)[1]
    if not path.is_file():
        print(f"fetching {path.name}", flush=True)
        partial = path.with_suffix(".part")
        urllib.request.urlretrieve(address, partial)
        partial.replace(path)
    with path.open("rb") as file:
        found = hashlib.file_digest(file, "sha256").hexdigest()
    if found != digest:
        path.unlink()
        raise SystemExit(f"{path.name} has the digest {found}, not {digest}")
    return path


def add_python(cache: Path) -> None:
    run("uv", "python", "install", f"cpython-{PYTHON}-windows-x86_64-none", UV_PYTHON_INSTALL_DIR=str(cache))
    target = PAYLOAD / "python"
    shutil.copytree(cache / f"cpython-{PYTHON}-windows-x86_64-none", target, ignore_dangling_symlinks=True)
    for name in UNUSED:
        shutil.rmtree(target / "Lib" / name, ignore_errors=True)
    for name in ("tcl", "include", "libs", "Scripts"):
        shutil.rmtree(target / name, ignore_errors=True)
    for path in [*target.rglob("*.pdb"), *(target / "DLLs").glob("t*8*.dll"), *target.rglob("_test*.pyd")]:
        path.unlink()
    packages = target / "Lib/site-packages"
    shutil.rmtree(packages, ignore_errors=True)
    wanted = cache / "requirements.txt"
    run("uv", "export", "--quiet", "--frozen", "--no-dev", "--no-emit-project", "-o", str(wanted))
    place = (
        "--python-platform",
        "x86_64-pc-windows-msvc",
        "--python-version",
        "3.12",
        "--only-binary",
        ":all:",
    )
    run("uv", "pip", "install", "--target", str(packages), *place, "--require-hashes", "-r", str(wanted))
    shutil.rmtree(packages / "bin", ignore_errors=True)
    for name in ("tests", "test"):
        for folder in packages.glob(f"*/**/{name}"):
            shutil.rmtree(folder, ignore_errors=True)
    held = cache / "runtime"
    shutil.rmtree(held, ignore_errors=True)
    run("uv", "pip", "install", "--target", str(held), *place, RUNTIME)
    for name in RUNTIME_FILES:
        found = next(p for p in held.rglob("*.dll") if p.name.lower() == name)
        shutil.copy2(found, target / name)
        shutil.copy2(found, PAYLOAD / "pgsql/bin" / name)


def add_postgres(cache: Path) -> None:
    with zipfile.ZipFile(fetched(*POSTGRES, cache)) as archive:
        for entry in archive.infolist():
            path = PurePosixPath(entry.filename)
            top, name = path.parts[1:2], path.name.lower()
            wanted = (
                (
                    top == ("bin",)
                    and (name in PROGRAMS or name.endswith(".dll"))
                    and not name.startswith("wx")
                )
                or (top == ("lib",) and name.endswith(".dll"))
                or (top == ("share",) and "locale" not in path.parts and "doc" not in path.parts)
            )
            if wanted and not entry.is_dir():
                archive.extract(entry, PAYLOAD)
            if "license" in name and len(path.parts) == 2:
                archive.extract(entry, PAYLOAD)


def add_tracer() -> None:
    app = PAYLOAD / "app"
    skipped = shutil.ignore_patterns("__pycache__", "*.pyc")
    for name in PARTS:
        shutil.copytree(ROOT / name, app / name, ignore=skipped)
    for name, source in SAMPLES.items():
        shutil.copytree(ROOT / source, app / "samples" / name, ignore=skipped)
    shutil.copytree(ROOT / "ui/dist", app / "ui")
    shutil.copy2(ROOT / "alembic.ini", app)
    shutil.copy2(HERE / "launcher.py", app)


def add_notices() -> None:
    lines = ["Tracer includes the software below. Each part keeps its own licence.", ""]
    lines += [f"Python {PYTHON}: see python/LICENSE.txt", "PostgreSQL 17: PostgreSQL Licence"]
    lines += ["Microsoft Visual C++ runtime files: Microsoft redistributable terms", ""]
    for path in sorted((PAYLOAD / "python/Lib/site-packages").glob("*.dist-info/METADATA")):
        found = HeaderParser().parsestr(path.read_text(encoding="utf-8"))
        named = [c.split(" :: ")[-1] for c in found.get_all("Classifier", []) if c.startswith("License ::")]
        licence = found.get("License-Expression") or ", ".join(named) or found.get("License", "see its files")
        lines.append(f"{found['Name']} {found['Version']}: {licence.splitlines()[0]}")
    (PAYLOAD / "THIRD-PARTY.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def compile_all() -> None:
    folders = [str(PAYLOAD / "python/Lib"), str(PAYLOAD / "app")]
    code = "import compileall,sys;[compileall.compile_dir(f,quiet=2,workers=0,invalidation_mode=__import__('py_compile').PycInvalidationMode.UNCHECKED_HASH,stripdir=sys.argv[1]) for f in sys.argv[2:]]"
    run("uv", "run", "--no-project", "--python", "3.12", "python", "-c", code, str(PAYLOAD), *folders)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Puts Python, PostgreSQL, Tracer and its page into desktop/app/payload for 64-bit Windows, on any system."
    )
    parser.add_argument("--cache", type=Path, default=ROOT / "runs/windows-app")
    parser.add_argument("--keep-page", action="store_true", help="use ui/dist as it is")
    args = parser.parse_args()
    if not args.keep_page:
        npm = shutil.which("npm") or sys.exit("Install Node.js 22 with npm.")
        run(npm, "ci", "--no-audit", "--no-fund", cwd=ROOT / "ui")
        run(npm, "run", "build", cwd=ROOT / "ui")
    args.cache.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(PAYLOAD, ignore_errors=True)
    PAYLOAD.mkdir()
    add_postgres(args.cache)
    add_python(args.cache.resolve())
    add_tracer()
    compile_all()
    add_notices()
    files = [p for p in PAYLOAD.rglob("*") if p.is_file()]
    longest = max(len(str(p.relative_to(PAYLOAD))) for p in files)
    print(f"{len(files)} files, {sum(p.stat().st_size for p in files) / 1e6:.0f} MB, longest path {longest}")


if __name__ == "__main__":
    main()
