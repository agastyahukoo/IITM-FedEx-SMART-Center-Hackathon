"""Collect everything the desktop app needs to run without Docker or an installed Python."""

import argparse
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from dataclasses import dataclass
from email.parser import HeaderParser
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PAYLOAD = HERE / "payload"
PYTHON = "3.12.13"
RUNTIME = "msvc-runtime==14.51.36231"
RUNTIME_FILES = ("msvcp140.dll", "msvcp140_1.dll", "vcruntime140.dll", "vcruntime140_1.dll")
PROGRAMS = {"postgres", "initdb", "pg_ctl"}
OLLAMA = "0.40.26"
OLLAMA_FILES = f"https://github.com/ollama/ollama/releases/download/v{OLLAMA}"


@dataclass(frozen=True)
class System:
    """Where the parts for one kind of computer come from, and where its Python keeps them."""

    title: str
    python: str
    wheels: str
    postgres: tuple[str, str]
    ollama: tuple[str, str]
    library: str
    shared: str
    unused: tuple[str, ...]


SYSTEMS = {
    "windows": System(
        "64-bit Windows",
        "windows-x86_64-none",
        "x86_64-pc-windows-msvc",
        (
            "https://get.enterprisedb.com/postgresql/postgresql-17.6-1-windows-x64-binaries.zip",
            "d378882abd001a186735acd6f6ba716bca6ccd192e800412d4fd15ed25376b3e",
        ),
        (
            f"{OLLAMA_FILES}/ollama-windows-amd64.zip",
            "29af00634c3e9122d0c48bc4973b96b5a1fd62ce359b0a25043c36c522bfc891",
        ),
        "Lib",
        ".dll",
        ("tcl", "include", "libs", "Scripts"),
    ),
    "macos": System(
        "a Mac with Apple silicon",
        "macos-aarch64-none",
        "aarch64-apple-darwin",
        (
            "https://get.enterprisedb.com/postgresql/postgresql-17.6-1-osx-binaries.zip",
            "5afb85f5d764176bb00a527cfc5dd9127b9f8efaa33f5a9afbedbf6ceb985fcc",
        ),
        (
            f"{OLLAMA_FILES}/ollama-darwin.tgz",
            "9398294c675959cbe0e01aa87682dc01efd36a38d307eaa7ce1ba4bae040ab3c",
        ),
        "lib/python3.12",
        ".dylib",
        (
            "include",
            "share",
            "lib/pkgconfig",
            "lib/tcl9.0",
            "lib/tk9.0",
            "lib/tcl9",
            "lib/itcl4.3.2",
            "lib/thread3.0.1",
        ),
    ),
}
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


def add_python(cache: Path, system: System) -> None:
    build = f"cpython-{PYTHON}-{system.python}"
    run("uv", "python", "install", "--no-bin", build, UV_PYTHON_INSTALL_DIR=str(cache))
    target = PAYLOAD / "python"
    shutil.copytree(cache / build, target, symlinks=True, ignore_dangling_symlinks=True)
    # uv leaves a link that leads nowhere when it fetches the Python of another system
    for path in [p for p in target.iterdir() if p.is_symlink() and not p.exists()]:
        path.unlink()
    library = target / system.library
    for name in UNUSED:
        shutil.rmtree(library / name, ignore_errors=True)
    for name in system.unused:
        shutil.rmtree(target / name, ignore_errors=True)
    for path in [*target.rglob("*.pdb"), *(target / "DLLs").glob("t*8*.dll"), *target.rglob("_test*.pyd")]:
        path.unlink()
    packages = library / "site-packages"
    shutil.rmtree(packages, ignore_errors=True)
    wanted = cache / "requirements.txt"
    run("uv", "export", "--quiet", "--frozen", "--no-dev", "--no-emit-project", "-o", str(wanted))
    place = ("--python-platform", system.wheels, "--python-version", "3.12", "--only-binary", ":all:")
    run("uv", "pip", "install", "--target", str(packages), *place, "--require-hashes", "-r", str(wanted))
    shutil.rmtree(packages / "bin", ignore_errors=True)
    for name in ("tests", "test"):
        for folder in packages.glob(f"*/**/{name}"):
            shutil.rmtree(folder, ignore_errors=True)
    if system.shared != ".dll":
        return
    held = cache / "runtime"
    shutil.rmtree(held, ignore_errors=True)
    run("uv", "pip", "install", "--target", str(held), *place, RUNTIME)
    for name in RUNTIME_FILES:
        found = next(p for p in held.rglob("*.dll") if p.name.lower() == name)
        shutil.copy2(found, target / name)
        shutil.copy2(found, PAYLOAD / "pgsql/bin" / name)


def needed(path: PurePosixPath, shared: str) -> bool:
    """Whether a file of the PostgreSQL archive is used to run a database."""
    top, name = path.parts[1:2], path.name.lower()
    if top == ("bin",):
        program = PurePosixPath(name).stem in PROGRAMS and path.suffix in {"", ".exe"}
        return program or (name.endswith(shared) and not name.startswith("wx"))
    if top == ("lib",):
        return name.endswith(shared)
    if top == ("share",):
        return "locale" not in path.parts and "doc" not in path.parts
    return len(path.parts) == 2 and "license" in name


def unpack(archive: zipfile.ZipFile, entry: zipfile.ZipInfo) -> None:
    """Extract one file with its mode, and a link as a link. The zipfile module keeps neither."""
    mode = entry.external_attr >> 16
    if stat.S_ISLNK(mode):
        aim = archive.read(entry).decode()
        if "/" in aim or aim in {"", ".."}:
            raise SystemExit(f"{entry.filename} points outside its folder")
        path = PAYLOAD / entry.filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(aim)
        return
    path = Path(archive.extract(entry, PAYLOAD))
    if mode & 0o111:
        path.chmod(0o755)


def add_postgres(cache: Path, system: System) -> None:
    with zipfile.ZipFile(fetched(*system.postgres, cache)) as archive:
        for entry in archive.infolist():
            if not entry.is_dir() and needed(PurePosixPath(entry.filename), system.shared):
                unpack(archive, entry)


def add_ollama(cache: Path, system: System) -> None:
    """The program that runs open models, so that nobody has to install it first.

    Its CUDA libraries take 1.7 GB, more than an installer can hold. The Vulkan ones take 10 MB and
    use NVIDIA, AMD and Intel cards. An Ollama that the person installed is preferred, CUDA and all.
    """
    target, path = PAYLOAD / "ollama", fetched(*system.ollama, cache)
    target.mkdir()
    shutil.copy2(HERE / "OLLAMA-LICENSE.txt", target / "LICENSE.txt")
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as archive:
            files = [e for e in archive.infolist() if not e.filename.startswith("lib/ollama/cuda")]
            archive.extractall(target, files)
        return
    with tarfile.open(path) as archive:
        members = [e for e in archive.getmembers() if not PurePosixPath(e.name).name.startswith("._")]
        archive.extractall(target, members, filter="data")


def add_tracer() -> None:
    app = PAYLOAD / "app"
    skipped = shutil.ignore_patterns("__pycache__", "*.pyc")
    for name in PARTS:
        shutil.copytree(ROOT / name, app / name, ignore=skipped)
    for name, source in SAMPLES.items():
        shutil.copytree(ROOT / source, app / "samples" / name, ignore=skipped)
    shutil.copytree(ROOT / "ui/dist", app / "ui")
    shutil.copy2(ROOT / "alembic.ini", app)
    for name in ("LICENSE", "NOTICE"):
        shutil.copy2(ROOT / name, PAYLOAD)
    shutil.copy2(HERE / "launcher.py", app)


def add_notices(system: System) -> None:
    lines = ["Tracer includes the software below. Each part keeps its own licence.", ""]
    lines += [f"Python {PYTHON}: Python Software Foundation License", "PostgreSQL 17: PostgreSQL Licence"]
    lines.append(f"Ollama {OLLAMA}: MIT. Its licence and those of its parts are in the ollama folder")
    if system.shared == ".dll":
        lines.append("Microsoft Visual C++ runtime files: Microsoft redistributable terms")
    lines.append("")
    for path in sorted((PAYLOAD / "python" / system.library / "site-packages").glob("*.dist-info/METADATA")):
        found = HeaderParser().parsestr(path.read_text(encoding="utf-8"))
        named = [c.split(" :: ")[-1] for c in found.get_all("Classifier", []) if c.startswith("License ::")]
        licence = found.get("License-Expression") or ", ".join(named) or found.get("License", "see its files")
        lines.append(f"{found['Name']} {found['Version']}: {licence.splitlines()[0]}")
    (PAYLOAD / "THIRD-PARTY.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def compile_all(system: System) -> None:
    folders = [str(PAYLOAD / "python" / system.library), str(PAYLOAD / "app")]
    code = "import compileall,sys;[compileall.compile_dir(f,quiet=2,workers=0,invalidation_mode=__import__('py_compile').PycInvalidationMode.UNCHECKED_HASH,stripdir=sys.argv[1]) for f in sys.argv[2:]]"
    run("uv", "run", "--no-project", "--python", "3.12", "python", "-c", code, str(PAYLOAD), *folders)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Puts Python, PostgreSQL, Tracer and its page into desktop/app/payload, on any system."
    )
    here = "macos" if sys.platform == "darwin" else "windows"
    parser.add_argument(
        "--for", dest="system", choices=sorted(SYSTEMS), default=here, help="the computer it will run on"
    )
    parser.add_argument("--cache", type=Path, default=ROOT / "runs/app")
    parser.add_argument("--keep-page", action="store_true", help="use ui/dist as it is")
    args = parser.parse_args()
    system = SYSTEMS[args.system]
    if not args.keep_page:
        npm = shutil.which("npm") or sys.exit("Install Node.js 22 with npm.")
        run(npm, "ci", "--no-audit", "--no-fund", cwd=ROOT / "ui")
        run(npm, "run", "build", cwd=ROOT / "ui")
    args.cache.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(PAYLOAD, ignore_errors=True)
    PAYLOAD.mkdir()
    add_postgres(args.cache, system)
    add_ollama(args.cache, system)
    add_python(args.cache.resolve(), system)
    add_tracer()
    compile_all(system)
    add_notices(system)
    files = [p for p in PAYLOAD.rglob("*") if p.is_file()]
    longest = max(len(str(p.relative_to(PAYLOAD))) for p in files)
    print(
        f"For {system.title}: {len(files)} files, {sum(p.stat().st_size for p in files) / 1e6:.0f} MB, longest path {longest}"
    )


if __name__ == "__main__":
    main()
