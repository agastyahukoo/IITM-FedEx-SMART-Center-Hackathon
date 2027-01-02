"""The optional compose files for llama.cpp and vLLM, and the domains the proxy lets through."""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.helpers import ROOT
from tracer.common.settings import EgressConfig

BASE = yaml.safe_load((ROOT / "compose.yaml").read_text())


@pytest.mark.parametrize("name", ["llamacpp", "vllm"])
def test_a_model_server_is_pinned_private_and_known_to_both_services(name: str) -> None:
    overlay = yaml.safe_load((ROOT / f"compose.{name}.yaml").read_text())["services"]
    server = overlay[name]
    assert re.search(r"@sha256:[0-9a-f]{64}$", server["image"]) and "ports" not in server
    assert not {n for n in server["networks"] if not (BASE["networks"][n] or {}).get("internal")}
    port = server["command"][server["command"].index("--port") + 1]
    for service in ("worker", "models"):
        listed = json.loads(overlay[service]["environment"]["TRACER_SERVERS__ADDRESSES"])
        assert listed == [f"http://{name}:{port}"]
        assert set(BASE["services"][service]["networks"]) & set(server["networks"])


def filters(tmp_path: Path, allowed: str) -> tuple[int, list[str]]:
    """Run the proxy's own start script with a stand-in for the proxy program."""
    script = (ROOT / "docker/proxy/start.sh").read_text()
    script = script.replace("/tmp/allowlist.txt", str(tmp_path / "list"))
    script = script.replace("/etc/tinyproxy/allowlist.txt", str(ROOT / "docker/proxy/allowlist.txt"))
    (tmp_path / "start.sh").write_text(script)
    done = subprocess.run(
        ["sh", str(tmp_path / "start.sh")],
        env=os.environ | {"ALLOWED_DOMAINS": allowed, "TINYPROXY": "true"},
        capture_output=True,
        text=True,
    )
    return done.returncode, (tmp_path / "list").read_text().split()


def test_the_proxy_lets_through_exactly_the_listed_domains(tmp_path: Path) -> None:
    status, patterns = filters(tmp_path, "hooks.slack.com, *.Webhook.office.com")
    assert status == 0
    shipped = (ROOT / "docker/proxy/allowlist.txt").read_text().split()
    added = [re.compile(p) for p in patterns if p not in shipped]
    passes = {
        host: any(p.search(host) for p in added)
        for host in (
            "hooks.slack.com",
            "acme.webhook.office.com",
            "webhook.office.com",
            "hooksXslack.com",
            "hooks.slack.com.evil.example",
            "evil-hooks.slack.com",
        )
    }
    assert [h for h, ok in passes.items() if ok] == ["hooks.slack.com", "acme.webhook.office.com"]


@pytest.mark.parametrize("wrong", [".*", "*", "com", "a b..com", "x$(id).com", "*.*.com", "slack.com|.*"])
def test_the_proxy_refuses_to_start_on_anything_else(wrong: str, tmp_path: Path) -> None:
    assert filters(tmp_path, wrong)[0] == 1


def test_both_containers_read_one_list() -> None:
    services = BASE["services"]
    asked = "${ALLOWED_DOMAINS:-}"
    assert services["proxy"]["environment"]["ALLOWED_DOMAINS"] == asked
    assert services["models"]["environment"]["TRACER_EGRESS__LISTED"] == asked
    assert EgressConfig(allowed=["a.example"], listed="b.example, c.example").fixed == [
        "a.example",
        "b.example",
        "c.example",
    ]
