import argparse
import json
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from tracer.common.settings import ConnectorsConfig, Settings
from tracer.common.timeutil import utcnow
from tracer.gateway.connectors.gather import Connectors, checked, destinations
from tracer.gateway.connectors.registry import Registry, RegistryError, load_registry


def described(registry: Registry) -> tuple[list[str], bool]:
    lines, complete = [], True
    for source in registry.sources:
        readable = os.access(source.credential.file, os.R_OK)
        complete &= readable or not source.enabled
        state = "enabled" if source.enabled else "disabled"
        held = "credential file readable" if readable else "credential file missing"
        lines.append(
            f"{source.name}: {source.provider}, project {source.project}, {source.environment},"
            f" {source.host}, {state}, {held}"
        )
    return lines, complete


def smoke(config: ConnectorsConfig, name: str) -> int:
    connectors = Connectors(config)
    found = [s for s in connectors.registry.sources if s.name == name]
    if not found:
        print(f"no source is named {name}", file=sys.stderr)
        return 2
    gathered = connectors.gather(found, utcnow())
    kinds: dict[str, int] = {}
    for record in gathered.records:
        kinds[record.source_type] = kinds.get(record.source_type, 0) + 1
    [summary] = gathered.sources
    print(json.dumps({**summary, "records_by_type": kinds, "notes": gathered.notes}, indent=1, default=str))
    return 0 if summary["outcome"] in {"ok", "empty"} else 1


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tracer.gateway.connectors")
    parser.add_argument("--registry", type=Path, help="source registry; the configured one by default")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="validate the registry without contacting a source")
    hosts = commands.add_parser("hosts", help="print every host the gateway must be allowed to reach")
    hosts.add_argument("--allowlist", action="store_true", help="as exact patterns for the outbound proxy")
    live = commands.add_parser("smoke", help="read one source once with its real credential")
    live.add_argument("--source", required=True)
    live.add_argument(
        "--authorised", action="store_true", help="confirm that the owner of the source approved this read"
    )
    given = parser.parse_args(arguments)
    config = Settings().connectors
    if given.registry:
        config = config.model_copy(update={"registry": given.registry})
    if config.registry is None:
        print("no source registry is configured", file=sys.stderr)
        return 2
    try:
        registry = checked(load_registry(config.registry))
        if given.command == "hosts":
            found = destinations(registry)
            print(
                "\n".join(f"^{re.escape(host)}$" for host in found) if given.allowlist else "\n".join(found)
            )
            return 0
        if given.command == "check":
            lines, complete = described(registry)
            print("\n".join(lines) or "the registry holds no sources")
            return 0 if complete else 1
        if not given.authorised:
            print("a live read needs --authorised", file=sys.stderr)
            return 2
        return smoke(config, given.source)
    except RegistryError as error:
        print(error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
