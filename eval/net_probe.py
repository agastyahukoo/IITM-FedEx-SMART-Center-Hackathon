import json
import socket
import sys
from pathlib import Path
from typing import Any

PORTS = {
    "postgres": 5432,
    "gateway": 8081,
    "api": 8080,
    "models": 8090,
    "ollama": 11434,
    "proxy": 8888,
    "model": 11443,
    "ingress": 8443,
    "sources-proxy": 8888,
    "identity-proxy": 8888,
}
SOURCES = ("api", "gateway", "worker", "models")
OUTSIDE = ("1.1.1.1", 443)


def expectations(compose: dict[str, Any]) -> dict[str, list[tuple[str, int, bool]]]:
    services, networks = compose["services"], compose["networks"]
    joined = {name: set(service.get("networks", [])) for name, service in services.items()}
    plan: dict[str, list[tuple[str, int, bool]]] = {}
    for source in (name for name in SOURCES if name in services):
        checks = [
            (target, port, bool(joined[source] & joined[target]))
            for target, port in PORTS.items()
            if target != source and target in services
        ]
        if not any(not (networks[n] or {}).get("internal", False) for n in joined[source]):
            checks.append((*OUTSIDE, False))
        plan[source] = checks
    return plan


def reachable(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def main() -> None:
    plan: dict[str, list[list[Any]]] = json.loads(sys.argv[2])
    failures = []
    for host, port, expected in plan[sys.argv[1]]:
        actual = reachable(host, port)
        if expected is False and actual:
            failures.append(f"{sys.argv[1]} reached {host}:{port}, which it must not")
        if expected is True and not actual:
            failures.append(f"{sys.argv[1]} could not reach {host}:{port}")
    print("\n".join(failures) or f"{sys.argv[1]}: isolation as declared")
    sys.exit(1 if failures else 0)


def plan_json(compose_file: Path, running: set[str]) -> str:
    import yaml

    plan = expectations(yaml.safe_load(compose_file.read_text()))
    return json.dumps(
        {
            source: [check for check in checks if check[2] is False or check[0] in running]
            for source, checks in plan.items()
        }
    )


if __name__ == "__main__":
    if sys.argv[1] == "--plan":
        print(plan_json(Path(sys.argv[2]), set(sys.argv[3].split(","))))
    else:
        main()
