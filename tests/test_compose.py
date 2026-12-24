from typing import Any

import yaml

from tests.helpers import ROOT

compose: dict[str, Any] = yaml.safe_load((ROOT / "compose.yaml").read_text())
services: dict[str, Any] = compose["services"]
networks: dict[str, Any] = compose["networks"]


def tokens(name: str) -> set[str]:
    return {k for k in services[name].get("environment", {}) if "GATEWAY_TOKEN" in k}


def test_api_is_not_on_the_network_the_gateway_listens_on() -> None:
    assert "internal" in services["gateway"]["networks"]
    assert "internal" not in services["api"]["networks"]
    assert "model" not in services["api"]["networks"]


def test_only_gateway_and_worker_hold_the_gateway_token() -> None:
    holders = {name for name in services if tokens(name)}
    assert holders == {"gateway", "worker"}


def test_each_service_gets_only_its_own_database_role() -> None:
    expected = {"api": "API", "worker": "WORKER", "gateway": "GATEWAY"}
    for name, role in expected.items():
        urls = {k for k in services[name]["environment"] if k.startswith("TRACER_DB__")}
        assert urls == {f"TRACER_DB__{role}_URL"}


def members(network: str) -> set[str]:
    return {name for name, service in services.items() if network in service.get("networks", [])}


def test_model_service_has_no_egress_and_only_the_worker_reaches_it() -> None:
    assert networks["model"]["internal"] is True
    assert members("model") == {"worker", "ollama"}
    assert "ports" not in services["ollama"]


def test_every_network_except_the_published_edge_and_egress_is_internal() -> None:
    open_networks = {name for name, spec in networks.items() if not (spec or {}).get("internal")}
    assert open_networks == {"edge", "egress"}


def test_worker_and_gateway_have_no_route_to_the_proxy_or_the_internet() -> None:
    open_networks = {name for name, spec in networks.items() if not (spec or {}).get("internal")}
    for name in ("worker", "gateway"):
        joined = set(services[name]["networks"])
        assert not joined & open_networks
        assert not joined & {"fetch", "egress", "edge", "control", "modelctl"}
        assert "ports" not in services[name]
        environment = services[name].get("environment", {})
        assert not {k for k in environment if "PROXY" in k.upper()}
        assert not any("proxy" in str(v) for v in environment.values())
    proxy_neighbours = {n for net in ("fetch", "egress") for n in members(net)}
    assert not proxy_neighbours & {"worker", "gateway", "api", "postgres"}


def test_only_ollama_uses_the_proxy() -> None:
    users = {
        name
        for name, service in services.items()
        if {"HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"} & {k.upper() for k in service.get("environment", {})}
    }
    assert users == {"ollama"}
    assert services["models"]["environment"]["TRACER_MANAGER__SEARCH_PROXY"] == "http://proxy:8888"
    assert services["ollama"]["environment"]["HTTPS_PROXY"] == "http://proxy:8888"
    assert "proxy" not in services["api"].get("depends_on", {})


def test_only_the_proxy_touches_the_open_egress_network_at_runtime() -> None:
    assert members("egress") == {"proxy", "model-prep"}
    assert members("fetch") == {"proxy", "ollama", "models"}


def test_the_api_has_no_path_to_ollama() -> None:
    assert not set(services["api"]["networks"]) & set(services["ollama"]["networks"])
    assert members("control") == {"api", "models"}
    assert members("modelctl") == {"models", "ollama"}
    environment = services["api"]["environment"]
    assert not any("ollama" in str(value) for value in environment.values())


def test_models_service_has_a_gpu_for_the_probe_only_and_its_own_role() -> None:
    device = services["models"]["deploy"]["resources"]["reservations"]["devices"][0]
    assert device["capabilities"] == ["utility"]
    assert {k for k in services["models"]["environment"] if k.startswith("TRACER_DB__")} == {
        "TRACER_DB__MODELS_URL"
    }
    assert services["models"]["volumes"] == ["ollama:/ollama-volume:ro"]
    assert "ports" not in services["models"]


def test_the_proxy_allows_only_the_model_registries() -> None:
    config = (ROOT / "docker/proxy/tinyproxy.conf").read_text()
    assert "FilterDefaultDeny Yes" in config and "ConnectPort 443" in config
    allowed = (ROOT / "docker/proxy/allowlist.txt").read_text().split()
    assert any("registry" in line for line in allowed)
    assert any("huggingface" in line for line in allowed)
    assert not any(line in {".*", "^.*$"} for line in allowed)


def test_evaluation_lock_is_the_default_so_make_up_shows_no_wizard() -> None:
    assert services["api"]["environment"]["TRACER_EVAL_LOCK"] == "${EVAL_LOCK:-true}"
    assert "EVAL_LOCK=false" in (ROOT / "Makefile").read_text()


def test_model_download_happens_in_a_setup_step_with_internet_access() -> None:
    prep = services["model-prep"]
    assert prep["profiles"] == ["setup"]
    assert prep["networks"] == ["egress"] and not networks["egress"]
    assert prep["volumes"][0].startswith("ollama:")


def test_ollama_is_pinned_new_enough_for_qwen3_and_reserves_a_gpu() -> None:
    image = services["ollama"]["image"]
    assert image == services["model-prep"]["image"]
    version = tuple(int(p) for p in image.split(":")[1].split("@")[0].split("."))
    assert version >= (0, 9, 0)
    verifier = yaml.safe_load((ROOT / "compose.verify.yaml").read_text())
    assert "@sha256:" in image and image in {s.get("image") for s in verifier["services"].values()}
    device = services["ollama"]["deploy"]["resources"]["reservations"]["devices"][0]
    assert device["driver"] == "nvidia" and "gpu" in device["capabilities"]


def test_cpu_override_removes_the_gpu_reservation() -> None:
    text = (ROOT / "compose.cpu.yaml").read_text()
    assert text.count("!reset") == 2 and "ollama" in text and "models" in text


def test_only_the_api_publishes_a_port() -> None:
    assert [n for n, s in services.items() if "ports" in s] == ["api"]


def test_the_published_address_is_the_one_the_startup_check_sees() -> None:
    api = services["api"]
    assert api["ports"] == ["${BIND:-127.0.0.1}:8080:8080"]
    assert api["environment"]["TRACER_AUTH__BIND"] == "${BIND:-127.0.0.1}"
    assert api["environment"]["TRACER_AUTH__DEMO_MODE"] == "${DEMO_MODE:-false}"


def test_the_runtime_probe_plan_matches_the_isolation_policy() -> None:
    from eval.net_probe import OUTSIDE, expectations

    plan = {
        source: {(host, port): ok for host, port, ok in checks}
        for source, checks in expectations(compose).items()
    }
    reach = {source: {host for (host, _), ok in checks.items() if ok} for source, checks in plan.items()}
    assert reach["worker"] == {"postgres", "gateway", "ollama"}
    assert reach["gateway"] == {"postgres"}
    assert reach["api"] == {"postgres", "models"}
    assert reach["models"] == {"postgres", "ollama", "proxy", "api"}
    assert all(plan[name][OUTSIDE] is False for name in ("worker", "gateway", "models"))
    assert OUTSIDE not in plan["api"]


def test_the_cpu_override_keeps_every_network() -> None:
    loader = type("ResetLoader", (yaml.SafeLoader,), {})
    loader.add_constructor("!reset", lambda _loader, _node: None)
    override: dict[str, Any] = yaml.load((ROOT / "compose.cpu.yaml").read_text(), Loader=loader)
    for service in override["services"].values():
        assert set(service) <= {"deploy", "environment"}
        assert set(service.get("environment", {})) <= {"TRACER_MODEL__NAME", "MODEL_NAME"}


def test_the_cpu_override_picks_the_smaller_model_everywhere() -> None:
    text = (ROOT / "compose.cpu.yaml").read_text()
    users = [
        n for n, s in services.items() if {"TRACER_MODEL__NAME", "MODEL_NAME"} & set(s.get("environment", {}))
    ]
    assert len(users) == text.count("${MODEL_NAME:-qwen3:4b-q4_K_M}") and "8b" not in text


def test_api_and_gateway_report_health() -> None:
    for name, path in (("api", "8080/api/v1/healthz"), ("gateway", "8081/healthz")):
        assert path in " ".join(services[name]["healthcheck"]["test"])


def test_each_service_meets_postgres_on_its_own_network() -> None:
    database = {n for n in services["postgres"]["networks"]}
    for name in ("migrate", "gateway", "worker", "api", "models"):
        assert set(services[name]["networks"]) & database == {f"db_{name}"}


def test_both_images_build_the_review_page() -> None:
    for name in ("Dockerfile", "docker/verifier/Dockerfile"):
        lines = (ROOT / name).read_text().splitlines()
        assert any(line.startswith("RUN") and "npm run build" in line for line in lines), name


def test_the_model_server_does_not_call_out_on_its_own() -> None:
    verifier = yaml.safe_load((ROOT / "compose.verify.yaml").read_text())
    for stack in (compose, verifier):
        assert stack["services"]["ollama"]["environment"]["OLLAMA_NO_CLOUD"] == "1"
