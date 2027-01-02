import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from eval.net_probe import OUTSIDE, expectations
from tests.helpers import ROOT

BASE = yaml.safe_load((ROOT / "compose.production.yaml").read_text())
OVERLAYS = {
    name: yaml.safe_load((ROOT / f"compose.production.{name}.yaml").read_text())
    for name in ("sources", "sso", "intake", "notify")
}
SERVICES: dict[str, dict[str, Any]] = BASE["services"]
RUNNING = {name: s for name, s in SERVICES.items() if name != "model-prep"}
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}")


def merged() -> dict[str, Any]:
    services = {name: dict(s) for name, s in SERVICES.items()}
    networks = dict(BASE["networks"])
    for overlay in OVERLAYS.values():
        networks |= overlay.get("networks", {})
        for name, extra in overlay["services"].items():
            held = services.setdefault(name, {})
            held["networks"] = [*held.get("networks", []), *extra.get("networks", [])]
            held["environment"] = held.get("environment", {}) | extra.get("environment", {})
    return {"services": services, "networks": networks}


@pytest.mark.parametrize(
    ("name", "service"),
    [*RUNNING.items()]
    + [(n, s) for o in OVERLAYS.values() for n, s in o["services"].items() if n.endswith("-proxy")],
)
def test_every_service_is_confined(name: str, service: dict[str, Any]) -> None:
    assert service["read_only"] is True and service["cap_drop"] == ["ALL"], name
    assert service["security_opt"] == ["no-new-privileges:true"] and "privileged" not in service
    assert not any("docker.sock" in str(v) for v in service.get("volumes", []))
    assert name.endswith("-proxy") or int(service["user"].split(":")[0]) > 0


def test_only_the_ingress_publishes_a_port() -> None:
    assert [name for name, s in SERVICES.items() if "ports" in s] == ["ingress"]
    assert not [name for o in OVERLAYS.values() for name, s in o["services"].items() if "ports" in s]


def test_no_secret_value_is_an_environment_variable() -> None:
    for name, service in merged()["services"].items():
        for variable, value in service.get("environment", {}).items():
            if re.search(r"PASSWORD|SECRET|TOKEN|_URL$|ADMIN", variable) and "://" not in str(value):
                assert variable.endswith("_FILE") or value == "" or "PUBLIC_URL" in variable, (name, variable)
    assert "PASSWORD=" not in (ROOT / "compose.production.yaml").read_text()


def test_each_service_holds_only_its_own_secrets() -> None:
    held = {name: set(s.get("secrets", [])) for name, s in SERVICES.items()}
    database = {n: {s for s in names if s.endswith("_url")} for n, names in held.items()}
    assert (database["api"], database["worker"], database["gateway"]) == (
        {"api_url"},
        {"worker_url"},
        {"gateway_url"},
    )
    assert {n for n, names in held.items() if "migrator_url" in names} == {"migrate", "operations"}
    assert {n for n, names in held.items() if "gateway_token" in names} == {"gateway", "worker"}
    assert not {s for n in ("ingress", "model") for s in held[n]} & {"session_secret", "gateway_token"}


def test_images_are_named_by_the_release_or_pinned() -> None:
    for name, service in SERVICES.items():
        assert DIGEST.search(service["image"]) or service["image"].startswith("${"), name
    for path in (ROOT / "Dockerfile", *sorted((ROOT / "docker").glob("*/Dockerfile"))):
        names: set[str] = set()
        for line in path.read_text().splitlines():
            if match := re.match(r"FROM (\S+)(?: AS (\S+))?", line):
                assert match[1] in names or DIGEST.search(match[1]), f"{path}: {line}"
                names |= {match[2]} if match[2] else set()
            if outside := re.search(r"--from=(\S+/\S+)", line):
                assert DIGEST.search(outside[1]), f"{path}: {line}"


def test_only_the_named_proxies_can_leave_the_deployment() -> None:
    whole = merged()
    open_networks = {name for name, spec in whole["networks"].items() if not (spec or {}).get("internal")}
    assert open_networks == {"edge", "egress", "setup"}
    leaving = {n for n, s in whole["services"].items() if set(s.get("networks", [])) & open_networks}
    assert leaving == {"ingress", "sources-proxy", "identity-proxy", "notify-proxy", "model-prep"}
    proxied = {
        n: {v for v in s["environment"].values() if "proxy:" in str(v)}
        for n, s in whole["services"].items()
        if s.get("environment")
    }
    assert proxied["gateway"] == {"http://sources-proxy:8888"}
    assert proxied["models"] == {"http://notify-proxy:8888"}
    assert proxied["api"] == {"http://identity-proxy:8888"} and not proxied["worker"]


def test_the_probe_plan_matches_the_isolation_policy() -> None:
    plan = {
        source: {(host, port): ok for host, port, ok in checks}
        for source, checks in expectations(merged()).items()
    }
    reach = {source: {host for (host, _), ok in checks.items() if ok} for source, checks in plan.items()}
    assert reach["worker"] == {"postgres", "gateway", "model"}
    assert reach["gateway"] == {"postgres", "worker", "sources-proxy"} - {"worker"}
    assert reach["api"] == {"postgres", "ingress", "identity-proxy", "models"}
    assert all(plan[name][OUTSIDE] is False for name in ("api", "worker", "gateway"))


def test_internal_traffic_is_encrypted() -> None:
    environment = SERVICES["worker"]["environment"]
    assert environment["TRACER_GATEWAY__URL"].startswith("https://")
    assert environment["TRACER_MODEL__URL"].startswith("https://")
    for name in ("api", "worker", "gateway", "migrate", "operations"):
        given = SERVICES[name]["environment"]
        assert (given["TRACER_DEPLOYMENT"], given["TRACER_TRANSPORT__MODE"]) == ("production", "tls"), name
    rules = (ROOT / "docker/production/pg_hba.conf").read_text().splitlines()
    assert {line.split()[0] for line in rules} == {"local", "hostssl"}
    for name in ("ingress", "model"):
        assert "listen" in (body := (ROOT / f"docker/production/{name}.conf").read_text())
        assert all(" ssl;" in line for line in body.splitlines() if "listen " in line)


def test_the_model_front_forwards_inference_only() -> None:
    body = (ROOT / "docker/production/model.conf").read_text()
    [allowed] = re.findall(r"location ~ \^/api/\(([^)]*)\)\$", body)
    assert set(allowed.split("|")) == {"tags", "version", "ps", "chat"}
    assert not re.search(r"pull|push|delete|create|copy", body)
    assert "models:/models:ro" in SERVICES["ollama"]["volumes"]


def test_new_secrets_are_random_private_and_never_replaced(tmp_path: Path) -> None:
    def create(folder: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(ROOT / "tools/production_init.py"), str(folder), "--host", "tracer.example"],
            capture_output=True,
            text=True,
        )

    folders = [tmp_path / "one", tmp_path / "two"]
    for folder in folders:
        done = create(folder)
        assert done.returncode == 0, done.stderr
        assert not [p for p in folder.rglob("*") if p.is_file() and p.stat().st_mode & 0o007]
    first, second = ({p.name: p.read_text() for p in (f / "secrets").iterdir()} for f in folders)
    assert first.keys() == second.keys() and not {n for n in first if first[n] == second[n]}
    values = [v for n, v in first.items() if n.startswith("password_") or n.endswith(("_token", "_secret"))]
    assert len(set(values)) == len(values) and min(map(len, values)) >= 32
    assert not any(v.strip() in done.stdout for v in first.values())
    assert set(BASE["secrets"]) >= {n for s in SERVICES.values() for n in s.get("secrets", [])}
    declared = {Path(s["file"]).name for s in BASE["secrets"].values()}
    assert declared <= first.keys()
    refused = create(folders[0])
    assert refused.returncode != 0 and "nothing was changed" in refused.stderr
    assert {p.name: p.read_text() for p in (folders[0] / "secrets").iterdir()} == first
    assert "outside the repository" in create(ROOT / "runs/never").stderr


def test_the_settings_file_answers_every_question_of_the_profile(tmp_path: Path) -> None:
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools/production_init.py"),
            str(tmp_path / "new"),
            "--host",
            "t.example",
        ],
        check=True,
        capture_output=True,
        env=os.environ,
    )
    given = {line.split("=")[0] for line in (tmp_path / "new/production.env").read_text().splitlines()}
    asked = set(re.findall(r"\$\{([A-Z_]+):\?", (ROOT / "compose.production.yaml").read_text()))
    assert asked <= given


def test_every_optional_file_only_adds_read_only_mounts() -> None:
    assert {p.name.split(".")[2] for p in ROOT.glob("compose.production.*.yaml")} == {*OVERLAYS, "gpu"}
    mounts = [v for o in OVERLAYS.values() for s in o["services"].values() for v in s.get("volumes", [])]
    assert len(mounts) == 7 and all(m.endswith(":ro") and ":?" in m for m in mounts)
