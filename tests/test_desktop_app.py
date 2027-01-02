import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from tests.helpers import ROOT

APP = ROOT / "desktop/app"


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"tracer_app_{name}", APP / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def launcher() -> ModuleType:
    return load("launcher")


def test_keys_are_random_private_and_kept(tmp_path: Path, launcher: ModuleType) -> None:
    keys = launcher.keys_of(tmp_path)
    assert launcher.keys_of(tmp_path) == keys
    assert len(set(keys.values())) == len(launcher.TOKENS) + len(launcher.ROLES)
    assert min(len(v) for v in keys.values()) >= 32
    assert (tmp_path / "keys.json").stat().st_mode & 0o077 == 0


def test_services_listen_on_this_computer_and_ignore_outside_settings(
    tmp_path: Path, launcher: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in (
        ("TRACER_AUTH__BIND", "0.0.0.0"),
        ("PGHOST", "elsewhere"),
        ("PYTHONPATH", "/elsewhere"),
    ):
        monkeypatch.setenv(name, value)
    app = launcher.App(tmp_path, tmp_path / "bin", tmp_path / "samples")
    settings = app.environment
    assert not {"TRACER_AUTH__BIND", "PGHOST", "PYTHONPATH"} & settings.keys()
    addresses = [v for k, v in settings.items() if k.startswith("TRACER_") and k.endswith("URL")]
    assert len(addresses) >= 9
    assert all("127.0.0.1" in address for address in addresses)
    ports = {settings[f"TRACER_{name}__PORT"] for name in ("AUTH", "GATEWAY", "MANAGER")}
    assert len(ports | {str(app.database.port)}) == 4


def test_commands_never_stop_the_app_by_mistake(
    tmp_path: Path, launcher: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    app = launcher.App(tmp_path, tmp_path / "bin", tmp_path / "samples")
    app.bring_in = lambda source: (_ for _ in ()).throw(launcher.Failed(f"no {source.name}"))
    assert app.obey("import /a/folder with spaces\n")
    assert json.loads(capsys.readouterr().out) == {"event": "problem", "text": "no folder with spaces"}
    assert app.obey("unknown") and app.obey("") and app.obey("import")
    assert capsys.readouterr().out == ""
    assert not app.obey("stop\n")


def test_a_service_that_keeps_stopping_is_reported(tmp_path: Path, launcher: ModuleType) -> None:
    class Ended:
        def poll(self) -> int:
            return 1

    app = launcher.App(tmp_path, tmp_path / "bin", tmp_path / "samples")
    app.running["worker"] = Ended()
    app.launch = lambda name: None
    for _ in range(launcher.RESTARTS):
        app.watch()
    with pytest.raises(launcher.Failed, match="worker"):
        app.watch()


def test_long_logs_are_set_aside(tmp_path: Path, launcher: ModuleType) -> None:
    (tmp_path / "api.log").write_bytes(b"x" * (launcher.LOG_BYTES + 1))
    (tmp_path / "worker.log").write_bytes(b"x")
    launcher.shorten(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["api.old", "worker.log"]


def test_the_build_holds_every_folder_the_services_need_and_no_answers() -> None:
    build = load("build")
    for name in (*build.PARTS, *build.SAMPLES.values()):
        assert (ROOT / name).is_dir(), name
    for source in build.SAMPLES.values():
        names = {p.name.lower() for p in (ROOT / source).rglob("*")}
        assert not {n for n in names if "truth" in n or "expected" in n}, source


def test_the_window_exposes_no_commands_to_the_page() -> None:
    settings = json.loads((APP / "src-tauri/tauri.conf.json").read_text())
    assert settings["app"]["security"]["capabilities"] == []
    assert settings["app"]["withGlobalTauri"] is False
    assert settings["bundle"]["publisher"] == "DesignBuildFly at MPSTME"
    assert (
        settings["identifier"]
        != json.loads((ROOT / "desktop/src-tauri/tauri.conf.json").read_text())["identifier"]
    )
    source = "".join(p.read_text() for p in (APP / "src-tauri/src").glob("*.rs"))
    assert "invoke_handler" not in source and "tauri::command" not in source


def test_a_folder_in_use_is_moved_once_it_is_free(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from testplatform.lab import platform

    rename, tries = Path.rename, []

    def busy(self: Path, target: Path) -> Path:
        tries.append(target)
        if len(tries) < 3:
            raise PermissionError
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", busy)
    monkeypatch.setattr(platform.time, "sleep", lambda _: None)
    (tmp_path / "from").mkdir()
    platform.move(tmp_path / "from", tmp_path / "to")
    assert (tmp_path / "to").is_dir() and len(tries) == 3


def test_the_long_form_of_a_windows_path_never_reaches_the_database(launcher: ModuleType) -> None:
    long = Path("\\\\?\\C:\\Users\\a b\\Tracer\\payload")
    assert str(launcher.everyday(long)) == "C:\\Users\\a b\\Tracer\\payload"
    for kept in (Path("/opt/tracer"), Path("\\\\?\\UNC\\server\\share")):
        assert launcher.everyday(kept) == kept


def test_a_failure_carries_the_words_of_the_program_that_failed(
    tmp_path: Path, launcher: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = launcher.App(tmp_path, tmp_path / "bin", tmp_path / "samples").database

    def refuse(name: str, *_: str) -> int:
        database.log.with_name(f"{name}.log").write_text("the program postgres was not found\n")
        return 1

    monkeypatch.setattr(database, "tool", refuse)
    with pytest.raises(launcher.Failed) as failed:
        database.create()
    assert failed.value.detail == "the program postgres was not found"
    assert not (tmp_path / "word").exists()


def test_the_page_opens_before_the_slow_parts_are_loaded(
    tmp_path: Path, launcher: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = launcher.App(tmp_path, tmp_path / "bin", tmp_path / "samples")
    steps: list[str] = []
    for name in ("load", "go", "launch"):
        monkeypatch.setattr(app, name, lambda service, name=name: steps.append(f"{name} {service}"))
    monkeypatch.setattr(app, "prepare", lambda: steps.append("prepare"))
    monkeypatch.setattr(app, "demo", lambda fault: "")
    monkeypatch.setattr(app, "wait_for", lambda address: None)
    monkeypatch.setattr(launcher, "tell", lambda event, **_: steps.append(event))
    status = io.BytesIO(b'{"needs_account": true}')
    monkeypatch.setattr(
        launcher.urllib.request,
        "build_opener",
        lambda *_: SimpleNamespace(open=lambda *_, **__: status),
    )
    app.start()
    assert steps.index("load api") < steps.index("prepare") < steps.index("go api")
    assert steps.index("ready") < steps.index("launch gateway") < steps.index("launch worker")


def test_tracer_goes_on_without_the_model_service(
    tmp_path: Path, launcher: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    app = launcher.App(tmp_path, tmp_path / "bin", tmp_path / "samples")
    app.running["models"] = SimpleNamespace(poll=lambda: 1)
    app.launch = lambda name: None
    for _ in range(launcher.RESTARTS + 2):
        app.watch()
    assert "models" not in app.running
    assert json.loads(capsys.readouterr().out)["event"] == "problem"


def test_the_language_libraries_load_only_when_text_is_masked() -> None:
    code = "import sys, tracer.api.app, tracer.worker.main; print([m for m in ('spacy', 'presidio_analyzer') if m in sys.modules])"
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "[]"


def test_the_database_gets_the_folder_as_it_is_outside_windows(tmp_path: Path, launcher: ModuleType) -> None:
    folder = tmp_path / "Zoë Ünder"
    assert launcher.plain(folder) == folder


@pytest.mark.parametrize(
    ("name", "shared", "kept"),
    [
        ("pgsql/bin/postgres", ".dylib", True),
        ("pgsql/bin/postgres.exe", ".dll", True),
        ("pgsql/bin/libpq.dll", ".dll", True),
        ("pgsql/bin/wxbase.dll", ".dll", False),
        ("pgsql/bin/psql", ".dylib", False),
        ("pgsql/lib/libpq.5.dylib", ".dylib", True),
        ("pgsql/lib/libpq.a", ".dylib", False),
        ("pgsql/share/postgresql/postgres.bki", ".dylib", True),
        ("pgsql/share/locale/de/postgres.mo", ".dylib", False),
        ("pgsql/pgAdmin 4.app/Contents/Info.plist", ".dylib", False),
    ],
)
def test_only_what_runs_a_database_is_taken_from_postgresql(name: str, shared: str, kept: bool) -> None:
    from pathlib import PurePosixPath

    assert load("build").needed(PurePosixPath(name), shared) is kept


def test_links_and_modes_survive_and_no_link_leaves_its_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import zipfile

    build = load("build")
    monkeypatch.setattr(build, "PAYLOAD", tmp_path / "payload")
    (tmp_path / "payload").mkdir()
    with zipfile.ZipFile(tmp_path / "a.zip", "w") as archive:
        for name, mode, text in (
            ("pgsql/bin/postgres", 0o100755, "program"),
            ("pgsql/lib/a.1.dylib", 0o100644, "library"),
            ("pgsql/lib/a.dylib", 0o120755, "a.1.dylib"),
            ("pgsql/lib/bad.dylib", 0o120755, "../../outside"),
        ):
            entry = zipfile.ZipInfo(name)
            entry.external_attr = mode << 16
            archive.writestr(entry, text)
    with zipfile.ZipFile(tmp_path / "a.zip") as archive:
        good, bad = archive.infolist()[:3], archive.infolist()[3]
        for entry in good:
            build.unpack(archive, entry)
        with pytest.raises(SystemExit, match="points outside"):
            build.unpack(archive, bad)
    held = tmp_path / "payload/pgsql"
    assert (held / "bin/postgres").stat().st_mode & 0o111
    assert (held / "lib/a.dylib").is_symlink() and (held / "lib/a.dylib").read_text() == "library"


def test_a_mac_gets_its_own_bundle_settings() -> None:
    settings = json.loads((APP / "src-tauri/tauri.macos.conf.json").read_text())["bundle"]
    assert settings["targets"] == ["app"] and settings["resources"] is None
    for icon in settings["icon"]:
        assert (APP / "src-tauri" / icon).is_file(), icon
